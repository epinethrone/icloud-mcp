"""Owner approval pages for outgoing mail and iMessages queued by the MCP tools.

An MCP client (possibly steered by injected text in an email) can only *queue* a message. It is delivered only after the
owner opens /outbox in a browser, types the owner password, reviews the exact message and presses Approve. No page here
is reachable by, or returns anything useful to, a caller who lacks the password.

With the dashboard on (the default) these pages are not served: every /outbox address answers with a redirect to
/dashboard/approvals, which shows the same queue and follows the dashboard's sign-in rules (OWNER_PASSWORD_LOGIN=false
then means passkey only for approvals too, instead of the owner password still releasing messages here).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import logging
import secrets
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from .auth import OwnerOAuthProvider, client_source
from .config import Settings
from .mail import SIMILAR_SENT, DraftGone, MailService, SendUnknown
from .safety import reveal

log = logging.getLogger(__name__)

_TOKEN_TTL = 600        # seconds an Approve/Discard button stays valid after the password was entered
_BODY_PREVIEW = 20000

_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}

_CSS = """
:root{color-scheme:light dark;--bg:#f5f5f7;--card:#fff;--text:#1d1d1f;--muted:#666;--th:#555;--line:#bbb;--quiet:#e8e8ed;--code:#f5f5f7;--accent:#0071e3;--err:#c00;--warn:#8a5300;--shadow:#0002}
@media (prefers-color-scheme:dark){:root{--bg:#000;--card:#1c1c1e;--text:#f5f5f7;--muted:#98989d;--th:#aeaeb2;--line:#48484a;--quiet:#3a3a3c;--code:#2c2c2e;--accent:#0a84ff;--err:#ff6961;--warn:#ffb340;--shadow:#0000}}
body{font:16px/1.5 -apple-system,system-ui,sans-serif;background:var(--bg);color:var(--text);margin:0;padding:1rem}
main{max-width:46rem;margin:0 auto}
.card{background:var(--card);padding:1.25rem;border-radius:14px;margin:1rem 0;box-shadow:0 2px 20px var(--shadow)}
h1{font-size:1.25rem;margin:.2rem 0 .6rem} h2{font-size:1.05rem;margin:0 0 .6rem}
table{border-collapse:collapse;width:100%} th{text-align:left;vertical-align:top;padding:.15rem .8rem .15rem 0;white-space:nowrap;color:var(--th)}
td{padding:.15rem 0;word-break:break-word;font-family:ui-monospace,Menlo,monospace;font-size:.9rem}
pre{background:var(--code);padding:.8rem;border-radius:8px;white-space:pre-wrap;word-break:break-word;max-height:26rem;overflow:auto;font-size:.9rem}
input[type=password]{width:100%;box-sizing:border-box;padding:.7rem;font-size:1rem;border:1px solid var(--line);background:var(--card);color:var(--text);border-radius:8px;margin:.5rem 0 1rem}
button{padding:.7rem 1.2rem;font-size:1rem;border-radius:8px;border:0;cursor:pointer;margin-right:.5rem}
.ok{background:var(--accent);color:#fff}.no{background:var(--quiet);color:var(--text)}.err{color:var(--err)}.warn{color:var(--warn)}.muted{color:var(--muted);font-size:.9rem}
"""


def _page(title: str, inner: str, status: int = 200) -> Response:
    body = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta name="color-scheme" content="light dark">'
            f"<title>{html.escape(title)}</title><style>{_CSS}</style></head><body><main>{inner}</main></body></html>")
    return HTMLResponse(body, status_code=status, headers=_HEADERS)


def _login_form(error: str = "", status: int = 200) -> Response:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return _page("Outgoing message approval", f"""<div class="card"><h1>Outgoing message approval</h1>
<p>Enter the owner password to review messages your agents have queued. Nothing is sent until you approve it here.</p>{err}
<form method="post" action="/outbox"><label for="pw">Owner password</label>
<input id="pw" type="password" name="password" autocomplete="current-password" autofocus required>
<button class="ok" type="submit">Review queue</button></form>
</div>""", status)


def _row(label: str, value: str) -> str:
    return f"<tr><th>{html.escape(label)}</th><td>{html.escape(value) if value else '<span class=muted>(none)</span>'}</td></tr>" if value or label in ("Cc", "Bcc") else ""


HTML_PART_WARNING = ("This email also has an HTML part, and most mail apps show that part instead of the plain text. "
                     "Read both parts shown for this email before approving: they can say different things.")


HIDDEN_CHARACTERS_WARNING = ("This contains characters nobody can see, which can carry hidden text to whoever receives it. "
                             "They are written out below as \u27e8U+...\u27e9.")


def as_shown(d: dict[str, Any]) -> dict[str, Any]:
    """A description as the owner has to see it: unseen characters written out, and hidden_characters set when what would be
    sent has any (the message it answers was written by someone else and has warnings of its own)."""
    out = reveal(d)
    return {**out, "hidden_characters": True} if any(out[k] != d[k] for k in d if k != "original") else out


def approval_warnings(d: dict[str, Any]) -> list[str]:
    """Everything about a queued email that needs a deliberate yes: warnings the original carried, recipients an
    agent added, an HTML part the plain text alone would not reveal, a similar message the owner sent since, and characters
    that cannot be seen."""
    found = list((d.get("original") or {}).get("safety_warnings") or [])
    if d.get("sent_similar"):
        found.append(SIMILAR_SENT)
    if d.get("agent_added_recipients"):
        found.append("A recipient's address was added to a contact by an agent, not by you.")
    if d.get("body_html"):
        found.append(HTML_PART_WARNING)
    if d.get("hidden_characters"):
        found.append(HIDDEN_CHARACTERS_WARNING)
    return found


def flagged(d: dict[str, Any]) -> str:
    found = approval_warnings(d)
    if not found:
        return ""
    return ('<p class="warn">Check this before approving:</p><ul>'
            + "".join(f"<li>{html.escape(w)}</li>" for w in found) + "</ul>")


def _preview(text: str) -> str:
    return text if len(text) <= _BODY_PREVIEW else text[:_BODY_PREVIEW] + "\n\n[... preview truncated; the full message is sent]"


def mail_parts_text(d: dict[str, Any]) -> str:
    """Both body parts as one plain-text block for a page that shows a single message text (the dashboard).
    The HTML part is shown as its visible text and as its source, so nothing in it stays hidden."""
    if not d.get("body_html"):
        return _preview(d["body"])
    return ("PLAIN-TEXT PART\n" + _preview(d["body"])
            + "\n\nHTML PART — what most recipients will see (visible text)\n" + _preview(d.get("body_html_text") or "")
            + "\n\nHTML SOURCE, exactly as it will be sent\n" + _preview(d["body_html"]))


def sent_line(result: dict[str, Any]) -> str:
    """'to a, b. The mail server refused c (...)': who really got it."""
    refused = result.get("refused") or {}
    line = f"to {', '.join(a for a in result.get('recipients', []) if a not in refused) or 'nobody'}."
    if refused:
        why = "; ".join(f"{a} ({' '.join(x.decode(errors='replace') if isinstance(x, bytes) else str(x) for x in v)})" for a, v in refused.items())
        line += f" The mail server refused {why}, so it did not go there."
    return line + (f" {result['warning']}" if result.get("warning") else "")


def uncertain_notes(mail: MailService) -> list[str]:
    """One line per message that may or may not have gone out, because the connection or this server stopped during the send."""
    try:
        tz = ZoneInfo(mail.s.default_timezone)
    except Exception:  # noqa: BLE001
        tz = None
    return [f"“{u['title'] or '(no subject)'}” to {', '.join(u['to'])} may or may not have gone out: sending was interrupted on "
            f"{datetime.fromtimestamp(u['at'], tz):%d %b, %H:%M}. Check with the recipient, and look in Drafts, before you send it again."
            for u in mail.outbox.uncertain()]


def register_outbox_routes(mcp: Any, provider: OwnerOAuthProvider, settings: Settings, mail: MailService | None,
                           imessage: Any = None, imessage_outbox: Any = None, audit: Any = None) -> None:
    if settings.dashboard:
        async def to_dashboard(_: Request) -> Response:
            return RedirectResponse("/dashboard/approvals", status_code=303, headers=_HEADERS)
        mcp.custom_route("/outbox", methods=["GET", "POST"])(to_dashboard)
        mcp.custom_route("/outbox/act", methods=["POST"])(to_dashboard)
        return
    login = _login_form

    def _discard(kind: str, item_id: str) -> bool:
        """False when it was no longer waiting: another tab was faster."""
        return mail.discard(item_id) is not None if kind == "mail" else outboxes[kind].claim(item_id) is not None
    key = secrets.token_bytes(32)  # per-process: buttons issued before a restart simply stop working
    events = getattr(mcp, "_icloud_events", None)

    def _decided(kind: str, item_id: str, decision: str) -> None:
        if events is not None:
            events.record(item_id, kind, decision)

    outboxes = {k: o for k, o in (("mail", mail.outbox if mail is not None else None), ("imessage", imessage_outbox)) if o is not None}

    def _tok(kind: str, item_id: str, sha: str, action: str, exp: int) -> str:
        return hmac.new(key, f"{kind}|{item_id}|{sha}|{action}|{exp}".encode(), hashlib.sha256).hexdigest()

    def _context_rows(d: dict[str, Any]) -> str:
        """Where the queued message came from: the original it answers or forwards, and recipients an agent put on a contact."""
        rows = ""
        if orig := d.get("original"):
            if orig.get("unavailable"):
                rows += _row("In reply to", "(the original message could not be read)")
            else:
                frm = ", ".join(f"{a.get('name', '')} <{a.get('email', '')}>".strip() for a in orig.get("from") or [] if isinstance(a, dict))
                rows += _row("In reply to", f"{orig.get('subject') or '(no subject)'} from {frm or '?'}" + (", bulk mail" if orig.get("bulk") else ""))
        if added := d.get("agent_added_recipients"):
            rows += _row("Agent-added address", ", ".join(added) + " (an agent put this address on a contact card recently)")
        return rows

    _flagged = flagged

    def _buttons(kind: str, q: Any, exp: int, send_label: str, override: bool = False, similar: bool = False) -> str:
        """similar: the page warns that the owner sent a similar message. The token says so, so that the tick stands for that warning too."""
        forms, sha = "", q.sha256 + "+similar" * similar
        for action, label, cls in (("approve", send_label, "ok"), ("discard", "Discard", "no")):
            forms += (f'<form method="post" action="/outbox/act" style="display:inline"><input type="hidden" name="id" value="{html.escape(q.id)}">'
                      f'<input type="hidden" name="kind" value="{kind}">'
                      f'<input type="hidden" name="action" value="{action}"><input type="hidden" name="exp" value="{exp}">'
                      f'<input type="hidden" name="tok" value="{_tok(kind, q.id, sha, action, exp)}">'
                      + (f'<label class="muted"><input type="checkbox" name="override" value="1"> I read the warning and still want this sent</label> '
                         if override and action == "approve" else "")
                      + f'<button class="{cls}" type="submit">{label}</button></form>')
        return forms

    def _all_tok(kind: str, qs: list[Any], exp: int) -> str:
        """Stands for exactly the messages shown: anything queued after the page was drawn is not covered."""
        ids = ",".join(f"{q.id}:{q.sha256}" for q in sorted(qs, key=lambda q: q.id))
        return _tok(kind, "*all*", hashlib.sha256(ids.encode()).hexdigest(), "discard_all", exp)

    def _discard_all_button(kind: str, qs: list[Any], exp: int) -> str:
        label = "iMessages" if kind == "imessage" else "emails"
        return (f'<form method="post" action="/outbox/act" style="display:inline"><input type="hidden" name="kind" value="{kind}">'
                f'<input type="hidden" name="action" value="discard_all"><input type="hidden" name="exp" value="{exp}">'
                f'<input type="hidden" name="ids" value="{html.escape(",".join(q.id for q in qs))}">'
                f'<input type="hidden" name="tok" value="{_all_tok(kind, qs, exp)}">'
                f'<button class="no" type="submit">Discard all {len(qs)} {label}</button></form>')

    def _queue_page(note: str = "") -> Response:
        """Blocking (the queue file, IMAP for the originals): the routes run it in a worker thread, off the event loop."""
        items = [(k, q) for k, o in outboxes.items() for q in o.pending()]
        contexts = mail.approval_contexts([q for k, q in items if k == "mail"], prune=True) if mail is not None else {}
        exp = int(time.time()) + _TOKEN_TTL
        recent = sum(1 for _, q in items if time.time() - q.created_at < 3600)
        parts = [f'<div class="card"><h1>Outgoing messages waiting for your approval</h1>{note}'
                 f'<p class="muted">{len(items)} waiting. Review the exact recipients and text below; this is what will be sent.</p>'
                 + (f'<p class="warn">An agent queued {recent} of these in the last hour. Approve only what you asked for.</p>' if recent else '')
                 + "".join(_discard_all_button(k, qs, exp) for k in outboxes
                           if len(qs := [q for kk, q in items if kk == k]) > 1)
                 + "".join(f'<p class="warn">{html.escape(n)}</p>' for n in (uncertain_notes(mail) if mail is not None else []))
                 + '</div>']
        for kind, q in items:
            mins = max(1, int((q.expires_at - time.time()) / 60))
            if kind == "imessage":
                d = as_shown(imessage.describe_queued(q))
                group = '<p class="warn">A group conversation: everyone in it receives this.</p>' if d["group"] else ""
                if d.get("hidden_characters"):
                    group += f'<p class="warn">{HIDDEN_CHARACTERS_WARNING}</p>'
                parts.append(f"""<div class="card"><h2>iMessage to {html.escape(d['to'] or d['chat_id'] or '')}</h2><table>
{_row('Conversation', d['chat_id'] or '')}</table>{group}
<pre>{html.escape(d['text'])}</pre><p class="muted">Sent from your Mac once you approve. Expires in about {mins} min. Approve only if you asked your agent to send this.</p>{_buttons(kind, q, exp, "Approve and send", override=bool(d.get("hidden_characters")))}</div>""")
                continue
            d = as_shown(mail.describe_queued(q, contexts.get(q.id)))
            atts = "".join(f"<li>{html.escape(str(a.get('filename')))} ({html.escape(str(a.get('content_type')))}, {a.get('size')} bytes)</li>"
                           for a in d["attachments"]) or ""
            if d.get("body_html"):
                body = (f'<h2>Plain-text part</h2><pre>{html.escape(_preview(d["body"]))}</pre>'
                        f'<h2>HTML part — what most recipients will see</h2>'
                        f'<p class="muted">The visible text of the HTML part, then its source exactly as it will be sent. '
                        f'Links, hidden text and anything else in the HTML are in the source.</p>'
                        f'<pre>{html.escape(_preview(d.get("body_html_text") or ""))}</pre>'
                        f'<h2>HTML source, exactly as it will be sent</h2><pre>{html.escape(_preview(d["body_html"]))}</pre>')
            else:
                body = f'<pre>{html.escape(_preview(d["body"]))}</pre>'
            flagged = _flagged(d)
            forms = _buttons(kind, q, exp, "Approve and send", override=bool(flagged), similar=d["sent_similar"])
            context = _context_rows(d)
            parts.append(f"""<div class="card"><h2>{html.escape(d['subject'] or '(no subject)')}</h2><table>
{_row('From', d['from'])}{_row('To', d['to'])}{_row('Cc', d['cc'])}{_row('Bcc', d['bcc'])}{_row('Replies go to', d['reply_to'])}
{_row('Will be delivered to', ', '.join(d['envelope_recipients']))}{context}
</table>{('<p class=warn>Attachments:</p><ul>' + atts + '</ul>') if atts else ''}{flagged}
{body}<p class="muted">Expires in about {mins} min. Approve only if you asked your agent to send this.</p>{forms}</div>""")
        if not items:
            parts.append('<div class="card"><p>Nothing is waiting.</p></div>')
        return _page("Outgoing message approval", "".join(parts))

    @mcp.custom_route("/outbox", methods=["GET"])
    async def outbox_get(_: Request) -> Response:
        return login()

    @mcp.custom_route("/outbox", methods=["POST"])
    async def outbox_post(request: Request) -> Response:
        form = await request.form()
        source = client_source(request, settings.client_ip_header)
        if not provider.login_allowed(source):
            return login("Too many failed attempts. Try again in 15 minutes.", 429)
        if not hmac.compare_digest(str(form.get("password", "")).encode(), settings.owner_password.encode()):
            provider.record_failure(source)
            log.warning("Failed owner-password attempt on /outbox")
            return login("Incorrect password.", 401)
        return await asyncio.to_thread(_queue_page)

    @mcp.custom_route("/outbox/act", methods=["POST"])
    async def outbox_act(request: Request) -> Response:
        form = await request.form()
        item_id, action, kind = str(form.get("id", "")), str(form.get("action", "")), str(form.get("kind", "mail"))
        try:
            exp = int(str(form.get("exp", "0")))
        except ValueError:
            exp = 0
        tok = str(form.get("tok", ""))
        box = outboxes.get(kind)
        if action == "discard_all":
            wanted = [x for x in str(form.get("ids", "")).split(",") if x]
            shown = [x for x in (box.pending() if box is not None else []) if x.id in wanted]
            if box is None or exp < time.time() or len(shown) != len(wanted) or not wanted:
                return _page("Outgoing message approval", '<div class="card"><p class="err">The queue changed or this request has expired. '
                             'Re-enter the owner password to see it as it is now.</p><p><a href="/outbox">Back</a></p></div>', 400)
            if not hmac.compare_digest(tok.encode(), _all_tok(kind, shown, exp).encode()):
                log.warning("Rejected /outbox/act discard_all with an invalid token")
                return _page("Outgoing message approval", '<div class="card"><p class="err">Invalid request. Re-enter the owner password.</p>'
                             '<p><a href="/outbox">Back</a></p></div>', 403)
            def claim_all() -> None:
                for x in shown:
                    if _discard(kind, x.id):
                        _decided(kind, x.id, "discarded")
            await asyncio.to_thread(claim_all)
            log.info("Owner discarded all %d queued %s messages", len(shown), kind)
            if audit is not None:
                audit.record("approval.discarded", actor="owner", via="password (/outbox)", summary=f"Discarded {len(shown)} queued {kind} messages", kind=kind)
            return await asyncio.to_thread(_queue_page, f'<p class="ok-note">Discarded {len(shown)}.</p>')
        q = next((x for x in box.pending() if x.id == item_id), None) if box is not None else None
        if action not in ("approve", "discard") or exp < time.time() or q is None:
            return _page("Outgoing message approval", '<div class="card"><p class="err">That request has expired or the message is no longer waiting.</p>'
                         '<p><a href="/outbox">Back</a></p></div>', 400)
        warned = hmac.compare_digest(tok.encode(), _tok(kind, q.id, q.sha256 + "+similar", action, exp).encode())
        if not warned and not hmac.compare_digest(tok.encode(), _tok(kind, q.id, q.sha256, action, exp).encode()):
            log.warning("Rejected /outbox/act with an invalid token")
            return _page("Outgoing message approval", '<div class="card"><p class="err">Invalid request. Re-enter the owner password.</p>'
                         '<p><a href="/outbox">Back</a></p></div>', 403)
        if action == "discard":
            if await asyncio.to_thread(_discard, kind, q.id):
                _decided(kind, q.id, "discarded")
            log.info("Owner discarded queued message %s", q.id)
            if audit is not None:
                audit.record("approval.discarded", actor="owner", via="password (/outbox)", summary=f"Discarded a queued {kind} message", kind=kind)
            return await asyncio.to_thread(_queue_page, '<p class="ok-note">Discarded.</p>')
        if str(form.get("override", "")) != "1":
            d = as_shown(await asyncio.to_thread((mail if kind == "mail" else imessage).describe_queued, q))   # the page's own source: the memo, else a fresh read
            if _flagged(d):
                log.info("Approval of %s refused without the override: it carries approval warnings", q.id)
                return await asyncio.to_thread(_queue_page, '<p class="err">Not sent: this message carries a warning above. '
                                               'Read it, then tick the box under it if you still want it sent.</p>')
        try:
            result = (await asyncio.to_thread(imessage.release, box, q.id) if kind == "imessage"
                      else await asyncio.to_thread(mail.release, q.id, warned=warned))
        except Exception as e:  # noqa: BLE001  -- release() re-queues unless the message may have gone out or its draft was dealt with, so the owner can retry or discard
            log.warning("Release of %s failed: %s", q.id, e)
            if getattr(e, "left_queue", False) or isinstance(e, (SendUnknown, DraftGone)):   # approved, and no longer queued
                _decided(kind, q.id, "approved")
            lead = {SendUnknown: "", DraftGone: "Not sent: "}.get(type(e), "Not sent (still queued): ")
            return await asyncio.to_thread(_queue_page, f'<p class="err">{lead}{html.escape(str(e))}</p>')
        log.info("Owner approved queued %s %s", kind, q.id)
        _decided(kind, q.id, "approved")
        if audit is not None:
            audit.record("approval.sent", actor="owner", via="password (/outbox)", summary=f"Approved a queued {kind} message", kind=kind,
                         recipients=list(result.get("recipients") or [result.get("to")] if isinstance(result, dict) else []))
        if kind == "imessage":
            status = result.get("status")
            word = {"sent": "Sent", "failed": "Not delivered", "unconfirmed": "Handed to Messages (not yet confirmed)"}.get(status, str(status))
            note = f'<p><b>{html.escape(word)}</b>: iMessage to {html.escape(result.get("to", ""))}. {html.escape(result.get("note", ""))}</p>'
            return await asyncio.to_thread(_queue_page, note)
        return await asyncio.to_thread(_queue_page, f'<p><b>Sent</b> {html.escape(sent_line(result))}</p>')
