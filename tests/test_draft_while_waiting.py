"""DRAFT_WHILE_WAITING: a message waiting for approval is also in Drafts, and whichever one the owner uses, it goes out once."""
import contextlib
import dataclasses
import datetime
import re
import threading
from email.utils import make_msgid

import pytest

from icloud_mcp import mailbulk
from icloud_mcp.mail import DraftGone, MailError, MailService, SendUnknown
from icloud_mcp.outbox import Outbox
from test_dashboard import SAME, client, signed_in, web  # noqa: F401
from test_drafts_and_folders import FakeIMAP, draft_bytes, env  # noqa: F401

REAL_SMTP_SEND = MailService._smtp_send
QUESTION = b"From: Alice <alice@example.org>\r\nTo: me@icloud.com\r\nSubject: Question\r\nMessage-ID: <1@example.org>\r\n\r\nCan you help?\r\n"


@pytest.fixture
def mail(env):  # noqa: F811
    svc, imap, sent = env
    svc = MailService(dataclasses.replace(svc.s, require_approval=True, draft_while_waiting=True))
    svc.fake, svc.sent, svc.flagged = imap, sent, []
    imap.add_flags = lambda uids, flags, silent=False: svc.flagged.append((imap.cur, uids, flags))
    return svc


def queue(mail, **kw):
    return mail.send(**{"to": ["bob@example.org"], "subject": "Hello", "body": "First text", **kw})


def drafts(mail):
    return [mail.fake.msgs[("Drafts", u)][0] for u in mail.fake.folders["Drafts"]]


def trash(mail):
    return len(mail.fake.folders["Deleted Messages"])


def test_a_queued_message_is_also_in_drafts_byte_for_byte(mail):
    r = queue(mail)
    (q,), (raw,) = mail.outbox.pending(), drafts(mail)
    assert r["status"] == "queued_for_owner_approval" and mail.sent == [] and "Drafts" in r["notice"]
    assert raw == q.raw and r["draft"] == q.draft == {"folder": "Drafts", "uid": mail.fake.folders["Drafts"][0], "uidvalidity": 7}


def test_approving_sends_once_and_trashes_the_draft(mail):
    qid = queue(mail)["outbox_id"]
    r = mail.release(qid)
    assert r["status"] == "sent" and r["draft_moved_to_trash"] is True and "warning" not in r
    assert len(mail.sent) == 1 and drafts(mail) == [] and trash(mail) == 1 and mail.outbox.pending() == []
    with pytest.raises(MailError):
        mail.release(qid)
    assert len(mail.sent) == 1


@pytest.mark.parametrize("owner_did", ["sent, edited or deleted it", "deleted it, not yet expunged", "renumbered"])
def test_a_draft_the_owner_dealt_with_in_mail_cancels_the_waiting_copy(mail, owner_did):
    r = queue(mail)
    uid = r["draft"]["uid"]
    if owner_did.startswith("sent"):
        mail.fake.folders["Drafts"].remove(uid)
        del mail.fake.msgs[("Drafts", uid)]
    elif owner_did.startswith("deleted"):
        mail.fake.msgs[("Drafts", uid)] = (mail.fake.msgs[("Drafts", uid)][0], (b"\\Draft", b"\\Deleted"))
    else:
        mail.fake.uv = 8
    with pytest.raises(DraftGone, match="cancelled"):
        mail.release(r["outbox_id"])
    assert mail.sent == [] and mail.outbox.pending() == []                 # and it can never be approved later


def test_discarding_trashes_the_draft(mail):
    r = queue(mail)
    assert mail.discard(r["outbox_id"]) == "Its draft is in Trash."
    assert mail.sent == [] and drafts(mail) == [] and trash(mail) == 1 and mail.outbox.pending() == []


def test_a_discard_still_takes_it_off_the_queue_when_the_mailbox_is_unreachable(mail, monkeypatch):
    r = queue(mail)
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: (_ for _ in ()).throw(MailError("no connection")))
    assert "still in Drafts" in mail.discard(r["outbox_id"])
    assert mail.outbox.pending() == []


def test_a_failed_send_keeps_both(mail, monkeypatch):
    r = queue(mail)
    monkeypatch.setattr(MailService, "_smtp_send", lambda self, m, rc, before=None: (_ for _ in ()).throw(MailError("SMTP send failed")))
    with pytest.raises(MailError, match="SMTP"):
        mail.release(r["outbox_id"])
    assert len(drafts(mail)) == 1 and [q.id for q in mail.outbox.pending()] == [r["outbox_id"]]


def test_an_unreachable_mailbox_sends_nothing_and_keeps_waiting(mail, monkeypatch):
    r = queue(mail)
    monkeypatch.setattr(MailService, "_select", staticmethod(lambda c, f, **kw: (_ for _ in ()).throw(MailError("Could not open the folder"))))
    with pytest.raises(MailError, match="Could not open"):
        mail.release(r["outbox_id"])
    assert mail.sent == [] and len(mail.outbox.pending()) == 1


def test_sent_but_the_draft_cannot_be_trashed_says_so_and_never_resends(mail, monkeypatch):
    r = queue(mail)
    monkeypatch.setattr(MailService, "_move_messages", staticmethod(lambda *a: (_ for _ in ()).throw(MailError("no"))))
    out = mail.release(r["outbox_id"])
    assert out["status"] == "sent" and "still in Drafts" in out["warning"] and mail.outbox.pending() == [] and len(mail.sent) == 1


def test_updating_the_draft_replaces_the_waiting_message(mail):
    first = queue(mail)
    second = mail.update_draft(first["draft"]["uid"], uidvalidity=7, body="Second text")
    assert second["status"] == "queued_for_owner_approval" and second["replaced_outbox_id"] == first["outbox_id"] != second["outbox_id"]
    (q,), (raw,) = mail.outbox.pending(), drafts(mail)
    assert b"Second text" in q.raw and raw == q.raw and trash(mail) == 1
    with pytest.raises(MailError):
        mail.release(first["outbox_id"])                                    # the old text can no longer be approved
    mail.release(second["outbox_id"])
    assert len(mail.sent) == 1 and "Second text" in mail.sent[0][0].get_content()


def test_a_refused_update_leaves_the_first_version_waiting(mail):
    first = queue(mail)
    mail.s = dataclasses.replace(mail.s, max_recipients=1)
    with pytest.raises(MailError, match="Too many"):
        mail.update_draft(first["draft"]["uid"], uidvalidity=7, cc=["carol@example.org"])
    assert [q.id for q in mail.outbox.pending()] == [first["outbox_id"]] and len(drafts(mail)) == 1


def test_a_reply_still_marks_the_original_answered_after_an_update(mail):
    uid = mail.fake.add("INBOX", QUESTION)
    r = mail.reply("INBOX", uid, "Yes")
    r = mail.update_draft(r["draft"]["uid"], uidvalidity=7, body="Yes, gladly")
    assert mail.flagged == [("Drafts", *mail.flagged[0][1:])]              # so far only the old draft's own removal
    out = mail.release(r["outbox_id"])
    assert out["original_marked_answered"] is True and ("INBOX", [uid], ["\\Answered"]) in mail.flagged
    assert mail.sent[0][0]["In-Reply-To"] == "<1@example.org>" and drafts(mail) == []


def test_an_update_that_loses_to_an_approval_changes_nothing(mail, monkeypatch):
    first = queue(mail)
    append = MailService._append_draft

    def approved_meanwhile(self, c, msg):
        out = append(self, c, msg)
        self.outbox.claim(first["outbox_id"])                               # the owner approves while the new version is being saved
        return out
    monkeypatch.setattr(MailService, "_append_draft", approved_meanwhile)
    with pytest.raises(MailError, match="just approved or discarded"):
        mail.update_draft(first["draft"]["uid"], uidvalidity=7, body="Second text")
    assert mail.outbox.pending() == [] and len(drafts(mail)) == 1 and b"First text" in drafts(mail)[0]


def test_an_update_while_it_is_being_sent_is_refused_and_does_not_cancel_the_send(mail, monkeypatch):
    r = queue(mail)

    def meanwhile(self, m, rc, before=None):
        with pytest.raises(MailError, match="just approved or discarded"):
            self.update_draft(r["draft"]["uid"], uidvalidity=7, body="Second text")
        before()                                                            # the draft is still there
        return {}
    monkeypatch.setattr(MailService, "_smtp_send", meanwhile)
    assert mail.release(r["outbox_id"])["status"] == "sent" and mail.outbox.pending() == []


def test_an_update_never_leaves_the_queue_without_an_entry(mail, monkeypatch):
    """Stopped at any point, the queue file on disk holds the old version or the new one, never neither and never both."""
    first, seen, save = queue(mail), [], Outbox._save

    def watched(self):
        save(self)
        seen.append([q.id for q in Outbox(mail.s.data_dir, 3600, 5).pending()])
    monkeypatch.setattr(Outbox, "_save", watched)
    second = mail.update_draft(first["draft"]["uid"], uidvalidity=7, body="Second text")
    assert seen == [[second["outbox_id"]]]


def test_nothing_changes_when_the_queue_cannot_be_saved(mail, monkeypatch):
    r = queue(mail)
    monkeypatch.setattr(Outbox, "_save", lambda self: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    for change in (lambda: mail.update_draft(r["draft"]["uid"], uidvalidity=7, body="Second text"), lambda: mail.discard(r["outbox_id"])):
        with pytest.raises(OSError):
            change()
    assert [q.id for q in mail.outbox.pending()] == [r["outbox_id"]]
    assert len(drafts(mail)) == 1 and b"First text" in drafts(mail)[0]


def test_a_draft_saved_without_an_answer_is_cleaned_up(mail):
    append = mail.fake.append

    def lost(*a, **kw):
        append(*a, **kw)
        raise MailError("connection lost")
    mail.fake.append = lost
    with pytest.raises(MailError, match="connection lost"):
        queue(mail)
    assert drafts(mail) == [] and mail.outbox.pending() == []


def test_the_draft_is_checked_after_the_connection_is_ready(mail, monkeypatch):
    """The owner sends the draft from Mail while the server is still signing in to SMTP."""
    r, wire = queue(mail), []

    class Conn:
        sock = None

        def send_message(self, *a, **kw):
            wire.append(a)
            return {}

    def slow_open(self):
        uid = r["draft"]["uid"]
        mail.fake.msgs[("Drafts", uid)] = (mail.fake.msgs[("Drafts", uid)][0], (b"\\Deleted",))
        return Conn()
    monkeypatch.setattr(MailService, "_smtp_send", REAL_SMTP_SEND)
    monkeypatch.setattr(MailService, "_smtp_open", slow_open)
    with pytest.raises(DraftGone):
        mail.release(r["outbox_id"])
    assert wire == [] and mail.outbox.pending() == []


def test_a_full_queue_leaves_no_draft_behind(mail):
    mail.outbox.max_items = 1
    queue(mail)
    with pytest.raises(MailError, match="already waiting"):
        queue(mail)
    assert len(drafts(mail)) == 1


def test_a_server_that_does_not_name_the_uid_is_searched(mail):
    append = mail.fake.append
    mail.fake.append = lambda *a, **kw: (append(*a, **kw), b"APPEND completed")[1]
    r = queue(mail)
    assert r["draft"]["uid"] == mail.fake.folders["Drafts"][0]


def test_the_link_to_the_draft_survives_a_restart(mail):
    r = queue(mail)
    again = Outbox(mail.s.data_dir, 3600, 5)
    assert again.pending()[0].draft == r["draft"]


def test_an_expired_approval_leaves_the_draft(mail):
    queue(mail)
    for q in mail.outbox.pending():
        q.expires_at = 0
    assert mail.outbox.pending() == [] and len(drafts(mail)) == 1


def test_a_saved_draft_the_owner_sent_meanwhile_is_not_sent_again(env):  # noqa: F811
    """Without the setting too: mail_send_draft queued it, then the owner sent it from Mail."""
    svc, imap, sent = env
    svc.s = dataclasses.replace(svc.s, require_approval=True)
    uid = imap.add("Drafts", draft_bytes(), (b"\\Draft",))
    qid = svc.send_draft(uid, uidvalidity=7)["outbox_id"]
    imap.msgs[("Drafts", uid)] = (imap.msgs[("Drafts", uid)][0], (b"\\Deleted",))
    with pytest.raises(DraftGone):
        svc.release(qid)
    assert sent == []


def test_after_a_send_nobody_can_judge_the_draft_stays_the_only_copy(mail, monkeypatch):
    r = queue(mail)
    monkeypatch.setattr(MailService, "_smtp_send", lambda self, m, rc, before=None: (_ for _ in ()).throw(SendUnknown("no answer")))
    with pytest.raises(SendUnknown, match="It is in Drafts"):
        mail.release(r["outbox_id"])
    assert len(drafts(mail)) == 1 and mail.outbox.pending() == []


def test_off_by_default(env):  # noqa: F811
    svc, imap, _ = env
    svc.s = dataclasses.replace(svc.s, require_approval=True)
    r = svc.send(to=["bob@example.org"], subject="x", body="y")
    assert "draft" not in r and imap.folders["Drafts"] == []


async def test_the_page_says_what_happened(web, monkeypatch):  # noqa: F811
    app, mcp, _, sent = web(DRAFT_WHILE_WAITING="true")
    mail, imap = mcp._icloud_dashboard.sources["mail"].mail, FakeIMAP()
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: contextlib.nullcontext(imap))
    monkeypatch.setattr(MailService, "resolve_folder", lambda self, c, n: {"sent": "Sent Messages", "drafts": "Drafts", "trash": "Deleted Messages"}.get(n.lower(), n))

    async def act(c, token, action):
        page = (await c.get("/dashboard/approvals")).text
        assert "A copy is in your Drafts" in page
        form = {"csrf": token, "kind": "mail", "action": action, "id": mail.outbox.pending()[0].id,
                "sha": re.search(r'name="sha" value="([0-9a-f]+)"', page)[1]}
        r = await c.post("/dashboard/approvals/act", data=form, headers=SAME)
        return r.text if r.status_code != 303 else (await c.get("/dashboard/approvals")).text

    async with client(app) as c:
        token = await signed_in(c)
        queue(mail)
        assert "Its draft is in Trash." in await act(c, token, "discard") and sent == []
        uid = queue(mail)["draft"]["uid"]
        imap.msgs[("Drafts", uid)] = (b"", (b"\\Deleted",))
        text = await act(c, token, "approve")
        assert "Not sent: Its draft was sent" in text and "still waiting" not in text and "Nothing is waiting" in text and sent == []


async def test_the_outbox_page_keeps_the_draft_in_step_too(web, monkeypatch):  # noqa: F811
    app, mcp, _, sent = web(DRAFT_WHILE_WAITING="true", DASHBOARD="false")
    imap = FakeIMAP()
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: contextlib.nullcontext(imap))
    monkeypatch.setattr(MailService, "resolve_folder", lambda self, c, n: {"sent": "Sent Messages", "drafts": "Drafts", "trash": "Deleted Messages"}.get(n.lower(), n))

    async def act(c, action):
        await mcp._tool_manager.get_tool("mail_send_message").run({"to": ["bob@example.org"], "subject": "Lunch", "body": "Noon"}, None)
        page = (await c.post("/outbox", data={"password": "correct-horse-battery"})).text
        if action == "approve":
            imap.msgs[("Drafts", imap.folders["Drafts"][0])] = (b"", (b"\\Deleted",))
        form = next(f for f in page.split("<form")[1:] if f'value="{action}"' in f)
        return (await c.post("/outbox/act", data=dict(re.findall(r'name="(id|kind|action|exp|tok)" value="([^"]*)"', form)))).text

    async with client(app) as c:
        assert "Discarded" in await act(c, "discard") and imap.folders["Drafts"] == [] and len(imap.folders["Deleted Messages"]) == 1
        text = await act(c, "approve")
        assert "Not sent: Its draft was sent" in text and "still queued" not in text and "Nothing is waiting" in text and sent == []


# ------------------------------------------------------------------ a draft dealt with in Mail leaves the page by itself
@pytest.fixture
def clock(monkeypatch):
    import icloud_mcp.mail as mail_mod
    now, real = [1000.0], mail_mod.time.time
    monkeypatch.setattr(mail_mod.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(mail_mod.time, "time", lambda: real() + now[0] - 1000)
    return now


def remove(mail, r, how="gone"):
    uid = r["draft"]["uid"]
    if how == "flag":
        mail.fake.msgs[("Drafts", uid)] = (mail.fake.msgs[("Drafts", uid)][0], (b"\\Deleted",))
    else:
        mail.fake.folders["Drafts"].remove(uid)
        del mail.fake.msgs[("Drafts", uid)]


@pytest.mark.parametrize("how", ["gone", "flag"])
def test_a_draft_dealt_with_in_mail_leaves_the_list_at_the_first_look(mail, clock, how):
    r, other = queue(mail), queue(mail, subject="Other")
    remove(mail, r, how)
    clock[0] += 31
    assert mail.drop_dealt_with() == ["Hello"]
    assert [q.id for q in mail.outbox.pending()] == [other["outbox_id"]] and trash(mail) == 0 and mail.sent == []


def test_a_draft_that_was_only_slow_to_show_up_stays(mail, clock):
    r = queue(mail)
    kept = mail.fake.msgs.pop(("Drafts", r["draft"]["uid"]))
    clock[0] += 15
    assert mail.drop_dealt_with() == [] and len(mail.outbox.pending()) == 1          # too new to call it gone
    mail.fake.msgs[("Drafts", r["draft"]["uid"])] = kept
    for _ in range(3):
        clock[0] += 15
        assert mail.drop_dealt_with() == []
    assert len(mail.outbox.pending()) == 1


@pytest.mark.parametrize("trouble", ["offline", "renumbered"])
def test_when_the_drafts_cannot_be_judged_everything_stays(mail, clock, monkeypatch, trouble):
    remove(mail, queue(mail))
    if trouble == "offline":
        monkeypatch.setattr(MailService, "imap", lambda self, **kw: (_ for _ in ()).throw(MailError("offline")))
    else:
        monkeypatch.setattr(MailService, "_select", lambda self, c, folder, **kw: 8)
    for _ in range(3):
        clock[0] += 15
        assert mail.drop_dealt_with() == []
    assert len(mail.outbox.pending()) == 1


def test_a_draft_queued_by_mail_send_draft_leaves_the_list_too(env, clock):  # noqa: F811
    svc, imap, _ = env
    svc.s = dataclasses.replace(svc.s, require_approval=True)
    uid = imap.add("Drafts", draft_bytes(), (b"\\Draft",))
    svc.send_draft(uid, uidvalidity=7)
    imap.msgs[("Drafts", uid)] = (imap.msgs[("Drafts", uid)][0], (b"\\Deleted",))
    clock[0] += 31
    assert svc.drop_dealt_with() == ["Lunch"] and svc.outbox.pending() == []


def test_no_mailbox_access_when_nothing_waits(mail, clock, monkeypatch):
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: pytest.fail("looked for nothing"))
    assert mail.drop_dealt_with() == []


async def test_the_open_page_and_the_activity_log_notice(web, monkeypatch, clock):  # noqa: F811
    app, mcp, _, sent = web(DRAFT_WHILE_WAITING="true")
    mail, imap = mcp._icloud_dashboard.sources["mail"].mail, FakeIMAP()
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: contextlib.nullcontext(imap))
    monkeypatch.setattr(MailService, "resolve_folder", lambda self, c, n: {"sent": "Sent Messages", "drafts": "Drafts", "trash": "Deleted Messages"}.get(n.lower(), n))
    async with client(app) as c:
        await signed_in(c)
        uid = queue(mail)["draft"]["uid"]
        first = (await c.get("/dashboard/state.json")).json()
        assert first["waiting"] == 1 and first["ids"] == [f"mail:{mail.outbox.pending()[0].id}"]
        imap.msgs[("Drafts", uid)] = (b"", (b"\\Deleted",))
        for _ in range(2):
            clock[0] += 15
            state = (await c.get("/dashboard/state.json")).json()
        assert state["waiting"] == 0 and state["ids"] == [] and state["v"] != first["v"] and sent == []
        assert "removed “Hello” from the waiting requests" in (await c.get("/dashboard/activity")).text


@pytest.mark.parametrize("path", ["/dashboard", "/dashboard/approvals"])
@pytest.mark.parametrize("how", ["draft left behind", "draft gone"])
async def test_a_page_opened_later_does_not_offer_what_was_already_sent_from_mail(web, monkeypatch, clock, path, how):  # noqa: F811
    app, mcp, _, _ = web(DRAFT_WHILE_WAITING="true")
    mail = mcp._icloud_dashboard.sources["mail"].mail
    mail.fake = FakeIMAP()
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: contextlib.nullcontext(mail.fake))
    monkeypatch.setattr(MailService, "resolve_folder", lambda self, c, n: {"sent": "Sent Messages", "drafts": "Drafts", "trash": "Deleted Messages"}.get(n.lower(), n))
    async with client(app) as c:
        await signed_in(c)
        r = queue(mail)
        row = f'data-key="mail:{r["outbox_id"]}"'
        assert row in (await c.get(path)).text
        if how == "draft gone":
            remove(mail, r)
        else:
            sent_from_app(mail)
        clock[0] += 60
        assert row in (await c.get(path, headers={"x-live": "1"})).text             # the page's own refresh relies on the poll
        page = (await c.get(path)).text
        assert row not in page and "1 waiting" not in page and mail.outbox.pending() == []


async def test_a_slow_mailbox_does_not_hold_the_page_up(web, monkeypatch):  # noqa: F811
    import icloud_mcp.dashboard as dash
    app, mcp, _, _ = web()
    go = threading.Event()
    monkeypatch.setattr(dash, "_LOOK_FIRST", 0.05)
    monkeypatch.setattr(mcp._icloud_dashboard, "tidy", lambda: go.wait(20))
    async with client(app) as c:
        await signed_in(c)
        try:
            assert (await c.get("/dashboard")).status_code == 200 and not go.is_set()
        finally:
            go.set()


# ------------------------------------------------------------------ sent from a mail app that leaves the draft behind
def sent_from_app(mail, *, subject="Hello", to="Bob <BOB@example.org>", body="First text", mid="<0A1B2C3D-4E5F@example.com>", after=30):
    """What a mail app files in Sent: its own Message-ID, a name in To, its own line breaks. The draft stays where it is."""
    raw = f"From: Me <me@icloud.com>\r\nTo: {to}\r\nSubject: {subject}\r\nMessage-ID: {mid}\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{body}\r\n".encode()
    uid = mail.fake.add("Sent Messages", raw, (b"\\Seen",))
    mail.fake.dates[("Sent Messages", uid)] = datetime.datetime.fromtimestamp(mail.outbox.pending()[0].created_at + after)


@pytest.mark.parametrize("body", ["First text", "First\r\ntext\r\n\r\nSent from my phone", "> First text", "\ufeffFirst\u200b text"])
def test_sent_from_mail_with_the_draft_left_behind_leaves_the_list_at_once(mail, clock, body):
    queue(mail)
    sent_from_app(mail, body=body)
    assert mail.drop_dealt_with() == ["Hello"] and mail.outbox.pending() == []
    assert drafts(mail) == [] and trash(mail) == 1 and mail.sent == []


def test_an_approval_right_after_sending_from_mail_does_not_send_it_twice(mail):
    r = queue(mail)
    sent_from_app(mail)
    with pytest.raises(DraftGone, match="already sent it from Mail"):
        mail.release(r["outbox_id"])
    assert mail.sent == [] and mail.outbox.pending() == [] and trash(mail) == 1


@pytest.mark.parametrize("kw", [{"subject": "Hello again"}, {"to": "carol@example.org"}, {"to": "bob@example.org, carol@example.org"},
                                {"after": -60}, {"mid": make_msgid(domain="example.com")}],
                         ids=["another subject", "another person", "one more person", "sent before", "approved here"])
def test_other_mail_in_sent_changes_nothing(mail, clock, kw):
    r = queue(mail)
    sent_from_app(mail, **kw)
    assert mail.drop_dealt_with() == [] and not mail.sent_similar(r["outbox_id"])
    assert mail.release(r["outbox_id"])["status"] == "sent" and len(mail.sent) == 1


def test_another_text_to_the_same_people_is_a_warning_not_a_verdict(mail, clock):
    r = queue(mail)
    sent_from_app(mail, body="Something else")
    assert mail.drop_dealt_with() == [] and mail.describe_queued(mail.outbox.pending()[0])["sent_similar"] is True
    assert mail.release(r["outbox_id"])["status"] == "sent" and len(mail.sent) == 1


def test_a_similar_message_found_only_at_the_last_look_asks_once(mail):
    r = queue(mail)
    sent_from_app(mail, body="Something else")
    with pytest.raises(MailError, match="same subject"):
        mail.release(r["outbox_id"])
    assert mail.sent == [] and len(mail.outbox.pending()) == 1
    assert mail.release(r["outbox_id"])["status"] == "sent" and len(mail.sent) == 1


def test_a_page_that_polls_during_the_send_does_not_make_it_ask_again(mail, clock, monkeypatch):
    r = queue(mail)
    sent_from_app(mail, body="Something else")
    mail.drop_dealt_with()

    def polled(self, m, rc, before=None):
        self.drop_dealt_with()                                              # the message is not in the queue at this moment
        before()
        return {}
    monkeypatch.setattr(MailService, "_smtp_send", polled)
    assert mail.release(r["outbox_id"])["status"] == "sent"


def test_when_sent_cannot_be_read_nothing_goes_out_and_it_keeps_waiting(mail, monkeypatch):
    r, select = queue(mail), MailService._select

    def refuse(c, folder, **kw):
        if folder == "Sent Messages":
            raise MailError("Could not open the folder")
        return select(c, folder, **kw)
    monkeypatch.setattr(MailService, "_select", staticmethod(refuse))
    with pytest.raises(MailError, match="Could not open"):
        mail.release(r["outbox_id"])
    assert mail.sent == [] and len(mail.outbox.pending()) == 1 and len(drafts(mail)) == 1


def test_a_mailbox_without_a_sent_folder_can_still_send(mail, monkeypatch):
    r, resolve = queue(mail), MailService.resolve_folder

    def none(self, c, name):
        if name == "sent":
            raise MailError("Could not locate the 'sent' folder on the server.")
        return resolve(self, c, name)
    monkeypatch.setattr(MailService, "resolve_folder", none)
    assert mail.release(r["outbox_id"])["status"] == "sent" and drafts(mail) == []


@pytest.mark.parametrize("dashboard", ["true", "false"])
async def test_the_page_warns_about_a_similar_message_and_wants_a_tick(web, monkeypatch, clock, dashboard):  # noqa: F811
    app, mcp, _, sent = web(DRAFT_WHILE_WAITING="true", DASHBOARD=dashboard)
    svc, imap = [], FakeIMAP()
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: (svc.append(self), contextlib.nullcontext(imap))[1])
    monkeypatch.setattr(MailService, "resolve_folder", lambda self, c, n: {"sent": "Sent Messages", "drafts": "Drafts", "trash": "Deleted Messages"}.get(n.lower(), n))
    await mcp._tool_manager.get_tool("mail_send_message").run({"to": ["bob@example.org"], "subject": "Hello", "body": "First text"}, None)
    mail = svc[0]
    mail.fake = imap
    async with client(app) as c:
        if dashboard == "true":
            token = await signed_in(c)
            before = (await c.get("/dashboard/state.json")).json()
            sent_from_app(mail, body="Something else")
            clock[0] += 15
            after = (await c.get("/dashboard/state.json")).json()
            assert after["waiting"] == before["waiting"] == 1 and after["v"] != before["v"]         # so an open page shows the warning
            page = (await c.get("/dashboard/approvals")).text
            form = {"csrf": token, "kind": "mail", "action": "approve", **dict(re.findall(r'name="(id|sha)" value="([^"]+)"', page))}
            path, kw = "/dashboard/approvals/act", {"headers": SAME}
        else:
            sent_from_app(mail, body="Something else")
            mail.drop_dealt_with()
            page = (await c.post("/outbox", data={"password": "correct-horse-battery"})).text
            approve = next(f for f in page.split("<form")[1:] if 'value="approve"' in f)
            form = dict(re.findall(r'name="(id|kind|action|exp|tok)" value="([^"]*)"', approve))
            path, kw = "/outbox/act", {}
        assert "you sent a message with the same subject to the same people" in page and 'name="override"' in page
        assert "Not sent" in (await c.post(path, data=form, **kw)).text and sent == []
        assert (await c.post(path, data={**form, "override": "1"}, **kw)).status_code in (200, 303) and len(sent) == 1


# ------------------------------------------------------------------ an agent cannot cancel a waiting message through its draft
WAITS = "waits for the owner's approval"


def bulk(mail, monkeypatch, folder, action, **kw):
    monkeypatch.setattr(mail.fake, "search", lambda crit, charset=None: list(mail.fake.folders[mail.fake.cur]))
    monkeypatch.setattr(mailbulk, "_message_ids", lambda c, uids: {u: f"<{u}@example.org>" for u in uids})
    return mailbulk.bulk_action(mail, folder, action, subject="Hello", **kw)


@pytest.mark.parametrize("dst", ["Sent", "Archive", "Trash", "Projects"])
def test_an_agent_cannot_move_or_delete_a_waiting_draft(mail, clock, dst):
    r = queue(mail)
    with pytest.raises(MailError, match=WAITS):
        mail.move("drafts", [r["draft"]["uid"]], dst, uidvalidity=7)
    with pytest.raises(MailError, match=WAITS):
        mail.delete("Drafts", [r["draft"]["uid"]], uidvalidity=7)
    for _ in range(3):
        clock[0] += 15
        assert mail.drop_dealt_with() == []
    assert len(drafts(mail)) == 1 and mail.release(r["outbox_id"])["status"] == "sent"


def test_nor_with_a_bulk_action_or_its_undo(mail, monkeypatch):
    uid = mail.fake.add("Projects", draft_bytes(), (b"\\Draft",))
    dry = bulk(mail, monkeypatch, "Projects", "move", destination="Drafts")
    done = bulk(mail, monkeypatch, "Projects", "move", destination="Drafts", dry_run=False, confirm_token=dry["confirm_token"])
    (uid,) = mail.fake.folders["Drafts"]
    mail.send_draft(uid, uidvalidity=7)
    with pytest.raises(MailError, match=WAITS):
        bulk(mail, monkeypatch, "Drafts", "trash")
    monkeypatch.setattr(mailbulk, "_search_ids", lambda c, ids: [uid])
    with pytest.raises(MailError, match=WAITS):
        mailbulk.bulk_undo(mail, done["action_id"])
    assert mail.fake.folders["Drafts"] == [uid] and len(mail.outbox.pending()) == 1


def test_nor_by_removing_or_renaming_the_folder_it_is_in(mail):
    uid = mail.fake.add("Projects/2026", draft_bytes(), (b"\\Draft",))
    mail.send_draft(uid, folder="Projects/2026", uidvalidity=7)
    for change in (lambda: mail.delete_folder("Projects/2026"), lambda: mail.update_folder("Projects/2026", "Other")):
        with pytest.raises(MailError, match=WAITS):
            change()


def test_nor_for_good_from_trash(mail):
    mail.s = dataclasses.replace(mail.s, allow_permanent_delete=True)
    uid = mail.fake.add("Deleted Messages", draft_bytes(), (b"\\Draft",))
    mail.send_draft(uid, folder="Trash", uidvalidity=7)
    with pytest.raises(MailError, match=WAITS):
        mail.delete("Trash", [uid], uidvalidity=7)
    assert trash(mail) == 1


def test_nor_while_it_is_being_sent(mail, monkeypatch):
    r = queue(mail)

    def meanwhile(self, m, rc, before=None):
        with pytest.raises(MailError, match=WAITS):
            self.delete("Drafts", [r["draft"]["uid"]], uidvalidity=7)
        before()
        return {}
    monkeypatch.setattr(MailService, "_smtp_send", meanwhile)
    assert mail.release(r["outbox_id"])["status"] == "sent"


def test_nothing_is_moved_into_sent_while_a_message_with_a_draft_waits(mail):
    uid, other = mail.fake.add("INBOX", QUESTION), mail.fake.add("Drafts", draft_bytes())
    r = queue(mail)
    with pytest.raises(MailError, match="counts as sent by the owner"):
        mail.move("INBOX", [uid], "Sent", uidvalidity=7)
    assert mail.fake.folders["INBOX"] == [uid]
    assert mail.move("Drafts", [other], "Archive", uidvalidity=7)["moved"] == [other]       # any other move is as before
    mail.discard(r["outbox_id"])
    assert mail.move("INBOX", [uid], "Sent", uidvalidity=7)["to"] == "Sent Messages"


def test_updating_a_draft_queued_by_mail_send_draft_replaces_it_too(env):  # noqa: F811
    svc, imap, sent = env
    svc.s = dataclasses.replace(svc.s, require_approval=True)
    uid = imap.add("Drafts", draft_bytes(), (b"\\Draft",))
    first = svc.send_draft(uid, uidvalidity=7)
    second = svc.update_draft(uid, uidvalidity=7, body="Second text")
    assert second["status"] == "queued_for_owner_approval" and second["replaced_outbox_id"] == first["outbox_id"]
    assert svc.send_draft(second["draft"]["uid"], uidvalidity=7)["outbox_id"] == second["outbox_id"]      # asked again: still one
    out = svc.release(second["outbox_id"])
    assert out["draft_moved_to_trash"] is True and len(sent) == 1 and "Second text" in sent[0][0].get_body().get_content()
    assert imap.folders["Drafts"] == [] and svc.outbox.pending() == []
