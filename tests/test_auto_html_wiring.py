"""MAIL_AUTO_HTML=true: mail written without body_html gets an HTML part built from the plain body."""
import contextlib
from email import message_from_bytes, policy

import pytest

import icloud_mcp.mail as mail_mod
from icloud_mcp.config import Settings
from icloud_mcp.mail import MailService
from test_drafts_and_folders import FakeIMAP, draft_bytes

ORIG = (b"From: Jane Doe <jane@example.org>\r\nTo: Me <me@icloud.com>\r\nSubject: Lunch\r\n"
        b"Date: Sat, 19 Sep 2026 10:05:00 +0200\r\nMessage-ID: <orig@example.org>\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\nAre you free?\r\n")


@pytest.fixture
def make(tmp_path, monkeypatch):
    def _make(**extra):
        env = dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="aaaa-bbbb-cccc-dddd", DATA_DIR=str(tmp_path),
                   MCP_PUBLIC_URL="https://mcp.example.com", MCP_OWNER_PASSWORD="x" * 16, SEND_REQUIRES_APPROVAL="false", MAIL_AUTO_HTML="true")
        env.update(extra)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(mail_mod, "TICKER", type("T", (), {"add": lambda self, fn: None})())
        svc = MailService(Settings.from_env())
        imap = FakeIMAP()
        monkeypatch.setattr(MailService, "imap", lambda self, **kw: contextlib.nullcontext(imap))
        monkeypatch.setattr(MailService, "_smtp_send", lambda self, msg, rcpts, **kw: {})
        return svc, imap
    return _make


def last(imap, folder="Drafts"):
    return message_from_bytes(imap.msgs[(folder, imap.folders[folder][-1])][0], policy=policy.default)


def parts(msg):
    plain = msg.get_body(("plain",))
    htm = msg.get_body(("html",))
    return (plain.get_content() if plain else None), (htm.get_content() if htm else None)


def test_setting_is_off_unless_turned_on(make, monkeypatch):
    svc, _ = make()
    assert svc.s.mail_auto_html is True
    monkeypatch.delenv("MAIL_AUTO_HTML")
    assert Settings.from_env().mail_auto_html is False


def test_instructions_mention_markdown_only_when_it_works(make):
    from icloud_mcp.instructions import build_instructions
    assert "light Markdown" in build_instructions(make()[0].s)
    assert "light Markdown" not in build_instructions(make(MAIL_PLAIN_TEXT_ONLY="true")[0].s)
    assert "light Markdown" not in build_instructions(make(MAIL_PLAIN_TEXT_ONLY="false", MAIL_AUTO_HTML="false")[0].s)


def test_draft_without_html_gets_formatted_html_and_clean_plain(make):
    svc, imap = make()
    svc.send(to="anna@example.org", subject="Plan", body="Hi Anna,\n\n**Confirm** by Friday:\n- Send CV\n- Book call",
             draft=True)
    msg = last(imap)
    assert msg.get_content_type() == "multipart/alternative"
    plain, htm = parts(msg)
    assert "Confirm by Friday:" in plain and "**" not in plain and "- Send CV" in plain
    assert "<b>Confirm</b>" in htm and "<ul><li>Send CV</li><li>Book call</li></ul>" in htm
    assert "<div><br></div>" in htm


def test_callers_own_html_is_used_unchanged(make):
    svc, imap = make()
    svc.send(to="anna@example.org", subject="T", body="plain **x**", body_html="<table><tr><td>x</td></tr></table>", draft=True)
    plain, htm = parts(last(imap))
    assert plain.startswith("plain **x**")
    assert "<table><tr><td>x</td></tr></table>" in htm and "<b>" not in htm


def test_switch_off_keeps_plain_text_only(make):
    svc, imap = make(MAIL_AUTO_HTML="false")
    svc.send(to="anna@example.org", subject="T", body="**x**", draft=True)
    msg = last(imap)
    assert msg.get_content_type() == "text/plain"
    assert "**x**" in msg.get_content()


def test_reply_gets_html_with_quote(make):
    svc, imap = make()
    uid = imap.add("INBOX", ORIG)
    svc.reply("INBOX", uid, "**Yes**, see you.", draft=True, uidvalidity=7)
    plain, htm = parts(last(imap))
    assert plain.startswith("Yes, see you.")
    assert "<b>Yes</b>, see you." in htm and "<blockquote" in htm and "Are you free?" in htm


def test_forward_note_gets_html(make):
    svc, imap = make()
    uid = imap.add("INBOX", ORIG)
    svc.forward("INBOX", uid, "bob@example.org", note="FYI **today**", draft=True, uidvalidity=7)
    plain, htm = parts(last(imap))
    assert plain.startswith("FYI today")
    assert htm.startswith("<div>FYI <b>today</b></div>")


def test_update_draft_with_new_body_gets_html_and_without_keeps_old(make):
    svc, imap = make()
    uid = imap.add("Drafts", draft_bytes(), (b"\\Draft",))
    r = svc.update_draft(uid, uidvalidity=7, subject="Lunch on Friday")
    assert last(imap).get_body(("html",)) is None                     # body untouched: no HTML invented
    r = svc.update_draft(r["uid"], uidvalidity=7, body="**New** text")
    plain, htm = parts(last(imap))
    assert plain.startswith("New text") and "<b>New</b> text" in htm


def test_layout_warnings_still_see_the_original_body(make):
    svc, _ = make()
    r = svc.send(to="anna@example.org", subject="T", body="<b>x</b>", draft=True)
    assert any("HTML tags" in w for w in r.get("layout_warnings", []))


def _html_original(html_body):
    from email.message import EmailMessage
    m = EmailMessage()
    m["From"] = "Anna <anna@example.org>"
    m["To"] = "me@example.com"
    m["Subject"] = "Q"
    m["Message-ID"] = "<o1@example.org>"
    m["Date"] = "Tue, 15 Dec 2026 10:00:00 +0000"
    m.set_content("Are you free?")
    m.add_alternative(html_body, subtype="html")
    return m


def _reply_html(html_body, body_html=None):
    from icloud_mcp.mail import build_reply
    r = build_reply(_html_original(html_body), sender=("Me", "me@example.com"), body="Yes", body_html="<div>Yes</div>")
    return r.get_body(preferencelist=("html",)).get_content()


def test_reply_quote_drops_cid_images_only():
    h = _reply_html('<html><body><p>Are you free?</p><img src="cid:logo@x"><IMG alt="a" SRC = \'CID:two\'>'
                    '<img src="https://example.org/p.png"></body></html>')
    assert "cid:" not in h.lower()
    assert '<img src="https://example.org/p.png">' in h
    assert "<blockquote" in h and "<p>Are you free?</p>" in h


def test_cid_image_stripping_is_linear():
    import time
    from icloud_mcp.mail import _carry_cid_images
    t0 = time.monotonic()
    _carry_cid_images("<img src=cid:x " * 100000, message_from_bytes(ORIG, policy=policy.default), 1000)
    assert time.monotonic() - t0 < 1.0


def test_plain_text_only_disables_auto_html(make, monkeypatch):
    svc, imap = make(MAIL_PLAIN_TEXT_ONLY="true")
    sent = []
    monkeypatch.setattr(MailService, "_smtp_send", lambda self, msg, rcpts, **kw: sent.append(msg) or {})
    uid = imap.add("INBOX", ORIG)
    svc.send(to="anna@example.org", subject="T", body="**x**")
    svc.reply("INBOX", uid, "**Yes**", uidvalidity=7)
    svc.forward("INBOX", uid, "bob@example.org", note="**FYI**", uidvalidity=7)
    assert len(sent) == 3
    for msg, marked in zip(sent, ("**x**", "**Yes**", "**FYI**")):
        assert not any(p.get_content_type() == "text/html" for p in msg.walk())
        assert marked in msg.get_content()                        # the text goes out as written
    old = imap.add("Drafts", draft_bytes(), (b"\\Draft",))
    svc.update_draft(old, uidvalidity=7, body="**New**")
    assert not any(p.get_content_type() == "text/html" for p in last(imap).walk())


def test_reply_with_from_address_keeps_auto_html(make):
    svc, imap = make(SENDER_ADDRESSES="alias@example.org")
    uid = imap.add("INBOX", ORIG.replace(b"To: Me <me@icloud.com>", b"To: Me <alias@example.org>"))
    svc.reply("INBOX", uid, "**Yes**", draft=True, uidvalidity=7)
    msg = last(imap)
    plain, htm = parts(msg)
    assert plain.startswith("Yes") and "<b>Yes</b>" in htm
    assert "alias@example.org" in msg["From"]
