"""DRAFT_WHILE_WAITING: a message waiting for approval is also in Drafts, and whichever one the owner uses, it goes out once."""
import base64
import contextlib
import dataclasses
import json
import pathlib
import re
import shutil
import subprocess
import threading
import types
import unicodedata
from email import policy
from email.message import EmailMessage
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
def test_a_draft_the_owner_dealt_with_in_mail_cancels_the_waiting_copy(mail, clock, owner_did):
    r = queue(mail)
    uid = r["draft"]["uid"]
    if owner_did.startswith("sent"):
        mail.fake.folders["Drafts"].remove(uid)
        del mail.fake.msgs[("Drafts", uid)]
    elif owner_did.startswith("deleted"):
        mail.fake.msgs[("Drafts", uid)] = (mail.fake.msgs[("Drafts", uid)][0], (b"\\Draft", b"\\Deleted"))
        clock[0] -= 31                                                      # a flag is there to see, so that one needs no time
    else:
        mail.fake.uv = 8
    clock[0] += 31
    with pytest.raises(DraftGone, match="cancelled"):
        mail.release(r["outbox_id"])
    assert mail.sent == [] and mail.outbox.pending() == []                 # and it can never be approved later


def test_an_approval_before_the_draft_shows_up_cancels_nothing(mail):
    """A draft that was just saved may not be there yet on the connection that looks for it."""
    r = queue(mail)
    kept = mail.fake.msgs.pop(("Drafts", r["draft"]["uid"]))
    with pytest.raises(MailError, match="Try again in half a minute") as e:
        mail.release(r["outbox_id"])
    assert not isinstance(e.value, DraftGone) and mail.sent == [] and [q.id for q in mail.outbox.pending()] == [r["outbox_id"]]
    mail.fake.msgs[("Drafts", r["draft"]["uid"])] = kept
    assert mail.release(r["outbox_id"])["status"] == "sent" and drafts(mail) == []


def test_a_discard_before_the_draft_shows_up_says_it_may_still_be_there(mail):
    r = queue(mail)
    del mail.fake.msgs[("Drafts", r["draft"]["uid"])]
    assert "may still be in Drafts" in mail.discard(r["outbox_id"]) and mail.outbox.pending() == []


def test_discarding_trashes_the_draft(mail):
    r = queue(mail)
    assert mail.discard(r["outbox_id"]) == "Its draft is in Trash."
    assert mail.sent == [] and drafts(mail) == [] and trash(mail) == 1 and mail.outbox.pending() == []


def test_a_discard_still_takes_it_off_the_queue_when_the_mailbox_is_unreachable(mail, monkeypatch):
    r = queue(mail)
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: (_ for _ in ()).throw(MailError("no connection")))
    assert "may still be in Drafts" in mail.discard(r["outbox_id"])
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
    assert again.pending()[0].sent_mark == {"folder": "Sent Messages", "uidvalidity": 7, "uidnext": r["draft"]["uid"]}      # noted before the draft was saved


def test_a_connection_lost_before_the_draft_is_saved_leaves_nothing(mail, monkeypatch):
    """A draft without an entry in the queue is one the owner could send next to the retry of the agent."""
    monkeypatch.setattr(mail.fake, "folder_status", lambda *a: (_ for _ in ()).throw(OSError("connection lost")))
    with pytest.raises(OSError):
        queue(mail)
    assert drafts(mail) == [] and mail.outbox.pending() == []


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
    mail.outbox.add(b"Subject: No draft\r\n\r\nHi", ["bob@example.org"])
    monkeypatch.setattr(MailService, "drop_dealt_with", lambda self: pytest.fail("looked for nothing"))
    mail.look_by_itself(clock[0])
    monkeypatch.undo()
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: pytest.fail("looked for nothing"))
    assert mail.drop_dealt_with() == [] and len(mail.outbox.pending()) == 1


def ticks(mail, clock, seconds, until=lambda: False):
    """The server's background thread calls its jobs every three seconds. Returns how many seconds passed."""
    start = clock[0]
    while clock[0] - start < seconds and not until():
        clock[0] += 3
        mail.look_by_itself(clock[0])
    return clock[0] - start


@pytest.mark.parametrize("how", ["draft gone", "draft left behind"])
def test_what_the_owner_sent_from_mail_leaves_the_queue_without_a_page_being_opened(mail, clock, how):
    log = []
    mail.audit = types.SimpleNamespace(record=lambda event, **kw: log.append((event, kw["actor"], kw["summary"])))
    r = queue(mail)
    ticks(mail, clock, 39)
    remove(mail, r) if how == "draft gone" else sent_from_app(mail)
    assert ticks(mail, clock, 600, until=lambda: not mail.outbox.pending()) <= 63
    assert log == [("approval.cancelled", "server", "Removed “Hello” from the waiting requests: its draft was sent, changed or deleted in Mail")]
    assert mail.sent == [] and drafts(mail) == []


def test_it_looks_every_minute_at_first_and_ever_less_often_after(mail, clock, monkeypatch):
    looks, imap = [], MailService.imap
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: (looks.append(clock[0]), imap(self, **kw))[1])
    mail.outbox.ttl = 2 * 86400
    queue(mail)
    looks.clear()
    ticks(mail, clock, 600)
    assert 9 <= len(looks) <= 11
    ticks(mail, clock, 5 * 3600 - 600)
    assert 1500 <= looks[-1] - looks[-2] <= 1900                            # half an hour after five hours
    ticks(mail, clock, 19 * 3600 - 60)
    assert 50 <= len(looks) <= 70                                           # in a whole day
    queue(mail, subject="Another")
    looks.clear()
    ticks(mail, clock, 600)
    assert 9 <= len(looks) <= 11 and len(mail.outbox.pending()) == 2        # a new one is looked after closely, whatever else waits


def test_a_mailbox_that_cannot_be_reached_is_not_asked_more_often(mail, clock, monkeypatch):
    queue(mail)
    looks = []
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: (looks.append(1), (_ for _ in ()).throw(MailError("offline")))[1])
    ticks(mail, clock, 600)
    assert 9 <= len(looks) <= 11 and len(mail.outbox.pending()) == 1


@pytest.mark.parametrize("dashboard", ["true", "false"])
async def test_the_server_looks_by_itself_with_and_without_the_dashboard(web, monkeypatch, clock, dashboard):  # noqa: F811
    import icloud_mcp.server as server_mod
    jobs, svc, imap = [], [], FakeIMAP()
    monkeypatch.setattr(server_mod, "TICKER", types.SimpleNamespace(add=jobs.append))
    app, mcp, _, _ = web(DRAFT_WHILE_WAITING="true", DASHBOARD=dashboard)
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: (svc.append(self), contextlib.nullcontext(imap))[1])
    monkeypatch.setattr(MailService, "resolve_folder", lambda self, c, n: {"sent": "Sent Messages", "drafts": "Drafts", "trash": "Deleted Messages"}.get(n.lower(), n))
    await mcp._tool_manager.get_tool("mail_send_message").run({"to": ["bob@example.org"], "subject": "Hello", "body": "First text"}, None)
    mail = svc[0]
    mail.fake = imap
    remove(mail, {"draft": mail.outbox.pending()[0].draft})
    clock[0] += 61
    for job in jobs:
        job(clock[0])
    assert mail.outbox.pending() == [] and [e["summary"] for e in mail.audit.entries(9, ("approval.",))] == [
        "Removed “Hello” from the waiting requests: its draft was sent, changed or deleted in Mail"]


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
def sent_from_app(mail, *, folder="Sent Messages", subject="Hello", to="Bob <BOB@example.org>", body="First text",
                  mid="<0A1B2C3D-4E5F@example.com>", files=(), data=b"%PDF"):
    """What a mail app files in Sent: its own Message-ID, a name in To, its own line breaks. The draft stays where it is."""
    m = EmailMessage(policy=policy.SMTP)
    m["From"], m["To"], m["Subject"], m["Message-ID"] = "Me <me@icloud.com>", to, subject, mid
    m.set_content(body)
    for name in files:
        m.add_attachment(data, maintype="application", subtype="pdf", filename=name)
    return mail.fake.add(folder, m.as_bytes(), (b"\\Seen",))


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
                                {"mid": make_msgid(domain="example.com")}],
                         ids=["another subject", "another person", "one more person", "approved here"])
def test_other_mail_in_sent_changes_nothing(mail, clock, kw):
    r = queue(mail)
    sent_from_app(mail, **kw)
    assert mail.drop_dealt_with() == [] and not mail.sent_similar(r["outbox_id"])
    assert mail.release(r["outbox_id"])["status"] == "sent" and len(mail.sent) == 1


@pytest.mark.parametrize("seen_by", ["the open page", "an approval"])
@pytest.mark.parametrize("planted", ["received mail", "another draft", "the draft itself"])
def test_what_was_in_sent_before_does_not_cancel_it(mail, clock, planted, seen_by):
    """An agent can file a copy in Sent and queue the same message right after. That copy says nothing about what the owner did."""
    if planted == "the draft itself":
        uid = mail.fake.add("Drafts", draft_bytes(), (b"\\Draft",))
        mail.move("Drafts", [uid], "Sent", uidvalidity=7)
        r = mail.send_draft(mail.fake.folders["Sent Messages"][-1], folder="Sent", uidvalidity=7)
    else:
        folder = "INBOX" if planted == "received mail" else "Drafts"
        mail.move(folder, [sent_from_app(mail, folder=folder)], "Sent", uidvalidity=7)
        r = queue(mail)
    if seen_by == "the open page":
        assert mail.drop_dealt_with() == [] and not mail.sent_similar(r["outbox_id"])
    assert mail.release(r["outbox_id"])["status"] == "sent" and len(mail.sent) == 1


def test_a_move_into_sent_and_a_message_queued_meanwhile_take_turns(mail, clock, monkeypatch):
    uid, move, queued = sent_from_app(mail, folder="INBOX"), MailService._move_messages, []

    def slow(c, uids, dst):                                                 # past its check, when nothing was waiting yet
        other = threading.Thread(target=lambda: queued.append(queue(mail)))
        other.start()
        other.join(0.3)
        assert queued == [] and mail.outbox.pending() == []
        waiting.append(other)
        return move(c, uids, dst)
    waiting = []
    monkeypatch.setattr(MailService, "_move_messages", staticmethod(slow))
    mail.move("INBOX", [uid], "Sent", uidvalidity=7)
    monkeypatch.setattr(MailService, "_move_messages", staticmethod(move))
    waiting[0].join(10)
    assert mail.drop_dealt_with() == [] and mail.release(queued[0]["outbox_id"])["status"] == "sent"


@pytest.mark.parametrize("act", ["delete", "move"])
def test_a_draft_cannot_be_taken_away_before_its_message_is_known_to_wait(mail, monkeypatch, act):
    """The uid the draft will get can be guessed, so an agent can ask for both in the same moment."""
    append, said, asked = MailService._append_draft, [], []

    def take(uid):
        try:
            said.append(mail.delete("Drafts", [uid], uidvalidity=7) if act == "delete" else mail.move("Drafts", [uid], "Archive", uidvalidity=7))
        except MailError as e:
            said.append(str(e))

    def slow(self, c, msg):
        draft = append(self, c, msg)
        asked.append(threading.Thread(target=take, args=(draft["uid"],)))
        asked[0].start()
        asked[0].join(0.3)
        assert said == [] and mail.outbox.pending() == []                   # it waits for its turn
        other = threading.Thread(target=lambda: said.append(mail.move("INBOX", [mail.fake.add("INBOX", QUESTION)], "Archive", uidvalidity=7)["to"]))
        other.start()
        other.join(10)
        assert said.pop() == "Archive"                                      # other mail does not
        return draft
    monkeypatch.setattr(MailService, "_append_draft", slow)
    r = queue(mail)
    asked[0].join(10)
    assert len(said) == 1 and WAITS in said[0] and len(drafts(mail)) == 1
    assert mail.release(r["outbox_id"])["status"] == "sent"


def test_moves_do_not_wait_for_each_other(mail):
    uid, done = mail.fake.add("INBOX", QUESTION), threading.Event()
    with mail._turn("move", "INBOX", "Archive"):
        threading.Thread(target=lambda: mail.move("INBOX", [uid], "Archive", uidvalidity=7) and done.set()).start()
        assert done.wait(5)


@pytest.mark.parametrize("folder", ["Drafts", "Projects/2026"])
@pytest.mark.parametrize("first", ["send", "change"])
def test_sending_and_changing_a_waiting_draft_at_once_leaves_one_waiting(mail, monkeypatch, first, folder):
    """Otherwise the old text waits as well, for a draft that is in Trash by then."""
    said, asked, early = [], [], []
    if folder == "Drafts":
        uid = queue(mail)["draft"]["uid"]
    else:
        uid = mail.fake.add(folder, draft_bytes(), (b"\\Draft",))
        mail.send_draft(uid, folder=folder, uidvalidity=7)

    def act(what):
        try:
            said.append(mail.send_draft(uid, folder=folder, uidvalidity=7) if what == "send" else
                        mail.update_draft(uid, folder=folder, uidvalidity=7, body="Second text"))
        except Exception as e:  # noqa: BLE001
            said.append(e)

    step = "_load_draft" if first == "send" else "_trash_draft"             # halfway through the first one, the other is asked for
    real = getattr(MailService, step)

    def slow(self, *a):
        out = real(self, *a) if first == "send" else None
        if not asked:
            asked.append(threading.Thread(target=act, args=("change" if first == "send" else "send",)))
            asked[0].start()
            asked[0].join(0.3)
            early.extend(said)
        return out if first == "send" else real(self, *a)
    monkeypatch.setattr(MailService, step, slow)
    act(first)
    asked[0].join(10)
    (q,), (raw,) = mail.outbox.pending(), drafts(mail)
    assert early == [] and len(said) == 2                                   # the other one waited for its turn
    assert raw == q.raw and b"Second text" in raw and mail.release(q.id)["status"] == "sent"


def test_without_approval_nobody_waits_for_a_draft_that_is_being_sent(env, monkeypatch):  # noqa: F811
    svc, imap, sent = env
    one, two = (imap.add("Drafts", draft_bytes(), (b"\\Draft",)) for _ in range(2))
    send, said, asked = MailService._smtp_send, [], []

    def slow(self, *a, **kw):
        if not asked:
            asked.append(threading.Thread(target=lambda: said.append(svc.send_draft(two, uidvalidity=7)["status"])))
            asked[0].start()
            asked[0].join(5)
            assert said == ["sent"]
            imap.cur = "Drafts"                                             # a connection of its own, which the fake does not have
        return send(self, *a, **kw)
    monkeypatch.setattr(MailService, "_smtp_send", slow)
    assert svc.send_draft(one, uidvalidity=7)["status"] == "sent" and len(sent) == 2


@pytest.mark.parametrize("act", ["move", "delete", "delete the folder"])
def test_a_saved_draft_that_is_being_moved_is_not_queued(env, monkeypatch, act):  # noqa: F811
    svc, imap, _ = env
    svc.s = dataclasses.replace(svc.s, require_approval=True)
    uid, move, asked, said = imap.add("Projects/2026", draft_bytes(), (b"\\Draft",)), MailService._move_messages, [], []

    def send():
        try:
            said.append(svc.send_draft(uid, folder="Projects/2026", uidvalidity=7))
        except Exception as e:  # noqa: BLE001
            said.append(e)

    def slow(c, uids, dst):                                                 # past its check, when nothing was waiting yet
        asked.append(threading.Thread(target=send))
        asked[0].start()
        asked[0].join(0.3)
        assert said == []
        return move(c, uids, dst)
    preview = svc.delete_folder("Projects/2026") if act == "delete the folder" else None
    monkeypatch.setattr(MailService, "_move_messages", staticmethod(slow))
    if preview:
        svc.delete_folder("Projects/2026", confirm_token=preview["confirm_token"])
    elif act == "move":
        svc.move("Projects/2026", [uid], "Archive", uidvalidity=7)
    else:
        svc.delete("Projects/2026", [uid], uidvalidity=7)
    asked[0].join(10)
    assert isinstance(said[0], (MailError, KeyError)) and svc.outbox.pending() == []


def test_each_message_is_compared_with_what_was_sent_since_it_was_queued(mail, clock):
    queue(mail)
    sent_from_app(mail)
    second = queue(mail)
    assert mail.drop_dealt_with() == ["Hello"] and [q.id for q in mail.outbox.pending()] == [second["outbox_id"]]
    assert mail.release(second["outbox_id"])["status"] == "sent"


def test_a_saved_draft_sent_from_mail_and_left_behind_is_noticed_too(env, clock):  # noqa: F811
    svc, svc.fake, sent = env
    svc.s = dataclasses.replace(svc.s, require_approval=True)
    svc.send_draft(svc.fake.add("Drafts", draft_bytes(), (b"\\Draft",)), uidvalidity=7)
    sent_from_app(svc, subject="Lunch", to="anna@example.org", body="Hi Anna,\n\nFriday?\n\nMe", files=["menu.pdf"], data=b"%PDF-1.4 x")
    assert svc.drop_dealt_with() == ["Lunch"] and svc.outbox.pending() == [] and sent == []


def test_what_the_owner_sent_before_an_update_still_counts(mail, clock):
    r = queue(mail)
    sent_from_app(mail)
    r = mail.update_draft(r["draft"]["uid"], uidvalidity=7, body="Second text")
    assert mail.drop_dealt_with() == [] and mail.sent_similar(r["outbox_id"])


@pytest.mark.parametrize("mark", [None, {"folder": "Sent Messages", "uidvalidity": 6, "uidnext": 1}], ids=["queued by an older version", "Sent renumbered"])
def test_without_a_place_to_count_from_sent_is_not_compared(mail, clock, mark):
    r = queue(mail)
    sent_from_app(mail)
    mail.outbox.pending()[0].sent_mark = mark
    assert mail.drop_dealt_with() == [] and mail.release(r["outbox_id"])["status"] == "sent"


@pytest.mark.parametrize("body,files,same", [
    ("Yes", ["menu.pdf", "Plan \u00e9t\u00e9.pdf"], True),
    ("Yes\n\nSent from my phone", ["extra.pdf", "MENU.PDF", unicodedata.normalize("NFD", "Plan \u00e9t\u00e9.pdf")], True),
    ("Yes, but cancel everything", ["menu.pdf", "Plan \u00e9t\u00e9.pdf"], False),
    ("Yes", ["menu.pdf"], False),
    ("Yes", [], False),
])
def test_more_text_on_the_same_line_or_a_missing_file_makes_it_another_message(mail, clock, body, files, same):
    data = base64.b64encode(b"%PDF").decode()
    r = queue(mail, body="Yes", attachments=[{"filename": n, "content_type": "application/pdf", "content_base64": data}
                                             for n in ("menu.pdf", "Plan \u00e9t\u00e9.pdf")])
    sent_from_app(mail, body=body, files=files)
    assert mail.drop_dealt_with() == (["Hello"] if same else []) and mail.sent_similar(r["outbox_id"]) is not same


@pytest.mark.parametrize("name", ["menu.pdf", None], ids=["named", "without a name"])
@pytest.mark.parametrize("data,same", [(b"%PDF\n1\n", True), (b"%PDF\r\n1\r\n", True), (b"%PDF\n2\n", False)],
                         ids=["the same file", "its lines end differently", "another file"])
def test_a_file_counts_by_its_contents_not_only_its_name(mail, clock, name, data, same):
    m = EmailMessage(policy=policy.SMTP)
    m["From"], m["To"], m["Subject"], m["Message-ID"] = "Me <me@icloud.com>", "bob@example.org", "Hello", "<1@example.org>"
    m.set_content("First text")
    m.add_attachment(b"%PDF\n1\n", maintype="application", subtype="pdf", filename=name)
    r = mail._queue_checked(m)
    sent_from_app(mail, files=[name], data=data)
    assert mail.drop_dealt_with() == (["Hello"] if same else []) and mail.sent_similar(r["outbox_id"]) is not same


def test_another_text_to_the_same_people_is_a_warning_not_a_verdict(mail, clock):
    r = queue(mail)
    sent_from_app(mail, body="Something else")
    assert mail.drop_dealt_with() == [] and mail.describe_queued(mail.outbox.pending()[0])["sent_similar"] is True
    assert mail.release(r["outbox_id"], warned=True)["status"] == "sent" and len(mail.sent) == 1


def test_a_similar_message_stops_the_approval_until_the_owner_saw_the_warning(mail):
    r = queue(mail)
    sent_from_app(mail, body="Something else")
    for _ in range(2):                                                      # that the server knows it is not enough
        with pytest.raises(MailError, match="same subject"):
            mail.release(r["outbox_id"])
        assert mail.sent == [] and len(mail.outbox.pending()) == 1
    assert mail.release(r["outbox_id"], warned=True)["status"] == "sent" and len(mail.sent) == 1


def test_a_page_that_polls_during_the_send_does_not_make_it_ask_again(mail, clock, monkeypatch):
    r = queue(mail)
    sent_from_app(mail, body="Something else")
    mail.drop_dealt_with()

    def polled(self, m, rc, before=None):
        self.drop_dealt_with()                                              # the message is not in the queue at this moment
        before()
        return {}
    monkeypatch.setattr(MailService, "_smtp_send", polled)
    assert mail.release(r["outbox_id"], warned=True)["status"] == "sent"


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
    assert mail.release(queue(mail)["outbox_id"])["status"] == "sent" and drafts(mail) == []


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


@pytest.mark.parametrize("dashboard", ["true", "false"])
async def test_a_tick_for_another_warning_does_not_cover_a_similar_message_sent_since(web, monkeypatch, clock, dashboard):  # noqa: F811
    app, mcp, _, sent = web(DRAFT_WHILE_WAITING="true", DASHBOARD=dashboard)
    svc, imap = [], FakeIMAP()
    monkeypatch.setattr(MailService, "imap", lambda self, **kw: (svc.append(self), contextlib.nullcontext(imap))[1])
    monkeypatch.setattr(MailService, "resolve_folder", lambda self, c, n: {"sent": "Sent Messages", "drafts": "Drafts", "trash": "Deleted Messages"}.get(n.lower(), n))
    await mcp._tool_manager.get_tool("mail_send_message").run({"to": ["bob@example.org"], "subject": "Hello", "body": "First text", "body_html": "<p>First text</p>"}, None)
    mail = svc[0]
    mail.fake = imap
    async with client(app) as c:
        token = await signed_in(c) if dashboard == "true" else ""
        for shown in (False, True):                                         # the page as it was before the owner sent the other one, and after
            if dashboard == "true":
                page, path, kw = (await c.get("/dashboard/approvals")).text, "/dashboard/approvals/act", {"headers": SAME}
                form = {"csrf": token, "kind": "mail", "action": "approve", **dict(re.findall(r'name="(id|sha)" value="([^"]+)"', page))}
            else:
                page, path, kw = (await c.post("/outbox", data={"password": "correct-horse-battery"})).text, "/outbox/act", {}
                approve = next(f for f in page.split("<form")[1:] if 'value="approve"' in f)
                form = dict(re.findall(r'name="(id|kind|action|exp|tok)" value="([^"]*)"', approve))
            assert "also has an HTML part" in page and ("you sent a message with the same subject" in page) is shown
            if not shown:
                sent_from_app(mail, body="Something else")
                clock[0] += 61
                mail.drop_dealt_with()                                      # so the server knows, but the open page does not say so
                assert mail.sent_similar(form["id"])
            r = await c.post(path, data={**form, "override": "1"}, **kw)
            assert ("you sent a message with the same subject" in r.text) is not shown and len(sent) == shown


def test_the_warning_is_kept_while_an_approval_is_being_refused(mail, clock, monkeypatch):
    qid, restore = queue(mail)["outbox_id"], mail.outbox.restore
    sent_from_app(mail, body="Something else")
    clock[0] += 61
    monkeypatch.setattr(mail.outbox, "restore", lambda q: (mail.drop_dealt_with(), restore(q)))      # an open page asks in that moment
    with pytest.raises(MailError, match="same subject"):
        mail.release(qid)
    assert mail.sent_similar(qid)


REFUSED = r"""
// Just enough of a page for dashboard.js: one open request with its box ticked, and a server that refuses to send it.
const asked = [], on = {}, tick = { checked: true }, send = { value: "approve", textContent: "Send" };
const make = () => ({ classList: { toggle() {} }, setAttribute() {}, appendChild() {} });
const main = { getAttribute: () => "/dashboard/approvals?item=mail:1", contains: () => false };
const form = { getAttribute: () => "/dashboard/approvals/act", closest: () => ({ getAttribute: () => "mail:1" }),
               querySelector: () => tick, querySelectorAll: () => [send] };
const page = { createElement: make, body: make(), visibilityState: "hidden", addEventListener: (type, fn) => { on[type] = fn; }, querySelectorAll: () => [],
               querySelector: s => s.endsWith("override]:checked") ? (tick.checked ? tick : null) : ["main", "main[data-live]"].includes(s) ? main : null };
const answer = async (url, how) => {
  asked.push([how.method || "GET", url]);
  return { ok: true, headers: { get: () => "application/json" }, json: async () => ({ ok: false, error: "Not sent" }), text: async () => "" };
};
new Function("document", "window", "location", "navigator", "fetch", "FormData", "DOMParser", "setInterval", require("fs").readFileSync(process.argv[1], "utf8"))(
  page, { fetch: answer, URLSearchParams, addEventListener() {} }, { hash: "", origin: "https://mcp.example.com" }, {}, answer,
  function () { return new Map(); }, function () { this.parseFromString = () => ({ querySelector: () => null }); }, () => 0);
on.submit({ target: form, submitter: send, preventDefault() {} });
setTimeout(() => { console.log(JSON.stringify({ asked, ticked: tick.checked, off: send.disabled })); process.exit(); }, 200);
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node runs the page's script")
def test_a_ticked_box_does_not_hold_back_the_page_after_a_refusal():
    """A ticked box puts off every refresh. After a refusal the new warning has to appear, or approving fails again and again."""
    script = pathlib.Path(MailService.__init__.__code__.co_filename).parent / "static" / "dashboard.js"
    out = subprocess.run(["node", "-e", REFUSED, str(script)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"asked": [["POST", "/dashboard/approvals/act"], ["GET", "/dashboard/approvals?item=mail%3A1"]],
                                      "ticked": False, "off": False}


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
