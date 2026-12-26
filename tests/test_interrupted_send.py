"""A send that breaks off is never offered for a second approval unless it certainly did not go out, and the owner is told."""
import contextlib
import dataclasses
import json
import re
import smtplib
import time

import pytest

from icloud_mcp.mail import MailError, MailService, SendUnknown
from icloud_mcp.outbox import Outbox
from test_dashboard import SAME, client, queue as queue_on_page, signed_in, web  # noqa: F401
from test_drafts_and_folders import draft_bytes, env  # noqa: F401

REAL_SMTP_SEND = MailService._smtp_send


@pytest.fixture
def mail(env):  # noqa: F811
    svc, svc.fake, svc.sent = env
    svc.s = dataclasses.replace(svc.s, require_approval=True)
    return svc


def queue(mail):
    return mail.send(to=["bob@example.org"], subject="Hello", body="First text")["outbox_id"]


def drafts(mail):
    return [mail.fake.msgs[("Drafts", u)][0] for u in mail.fake.folders["Drafts"]]


class Conn:
    """An SMTP connection that takes the message and then behaves as told."""
    sock = None

    def __init__(self, outcome):
        self.outcome, self.accepted = outcome, 0

    def send_message(self, *a, **kw):
        self.accepted += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome or {}

    def noop(self):
        return (250, b"ok")

    def close(self):
        pass
    quit = close


def wired(monkeypatch, outcome):
    conn = Conn(outcome)
    monkeypatch.setattr(MailService, "_smtp_send", REAL_SMTP_SEND)
    monkeypatch.setattr(MailService, "_smtp_open", lambda self: conn)
    return conn


LOST = [smtplib.SMTPServerDisconnected("Connection unexpectedly closed"), TimeoutError("timed out"), ConnectionResetError("reset")]


@pytest.mark.parametrize("outcome", LOST, ids=lambda e: type(e).__name__)
def test_a_lost_connection_is_never_offered_again(mail, monkeypatch, outcome):
    conn, qid = wired(monkeypatch, outcome), queue(mail)
    with pytest.raises(SendUnknown, match="may or may not have gone out.*It is in Drafts"):
        mail.release(qid)
    assert mail.outbox.pending() == [] and len(drafts(mail)) == 1 and b"First text" in drafts(mail)[0]
    with pytest.raises(MailError, match="no longer waiting"):
        mail.release(qid)
    assert conn.accepted == 1
    (note,) = mail.outbox.uncertain()
    assert note["title"] == "Hello" and note["to"] == ["bob@example.org"]
    assert [u["id"] for u in Outbox(mail.s.data_dir, 3600, 5).uncertain()] == [note["id"]]          # and after a restart


@pytest.mark.parametrize("outcome, unknown", [
    (smtplib.SMTPDataError(550, b"no"), False), (smtplib.SMTPDataError(451, b"later"), False), (smtplib.SMTPDataError(421, b"closing"), False),
    (smtplib.SMTPNotSupportedError("8bit"), False), (smtplib.SMTPRecipientsRefused({"bob@example.org": (550, b"no")}), False),
    (smtplib.SMTPSenderRefused(550, b"no", "x"), False),
    (smtplib.SMTPDataError(-1, b"garbage"), True), (smtplib.SMTPDataError(251, b"fine"), True),
    (smtplib.SMTPResponseException(500, "Line too long."), True)], ids=repr)
def test_only_a_clear_refusal_keeps_it_waiting(mail, monkeypatch, outcome, unknown):
    wired(monkeypatch, outcome)
    qid = queue(mail)
    with pytest.raises(MailError) as e:
        mail.release(qid)
    assert isinstance(e.value, SendUnknown) == unknown
    assert [q.id for q in mail.outbox.pending()] == ([] if unknown else [qid]) and len(mail.outbox.uncertain()) == (1 if unknown else 0)


def test_a_connection_that_never_opened_keeps_it_waiting(mail, monkeypatch):
    monkeypatch.setattr(MailService, "_smtp_send", REAL_SMTP_SEND)
    monkeypatch.setattr(MailService, "_smtp_open", lambda self: (_ for _ in ()).throw(ConnectionRefusedError("no")))
    queue(mail)
    with pytest.raises(MailError, match="Nothing was sent"):
        mail.release(mail.outbox.pending()[0].id)
    assert len(mail.outbox.pending()) == 1 and mail.outbox.uncertain() == []


def test_a_direct_send_tells_the_agent_the_same(mail, monkeypatch):
    mail.s = dataclasses.replace(mail.s, require_approval=False)
    wired(monkeypatch, LOST[0])
    with pytest.raises(SendUnknown, match="Do not send it again before the owner has checked"):
        mail.send(to=["bob@example.org"], subject="Hello", body="First text")


def test_a_normal_send_leaves_no_note(mail, monkeypatch):
    wired(monkeypatch, None)
    assert mail.release(queue(mail))["status"] == "sent"
    assert mail.outbox.uncertain() == [] and "uncertain" not in json.loads(mail.outbox.path.read_text())


def test_a_server_that_stops_during_a_send_says_so_when_it_starts(mail, monkeypatch):
    class Stopped(BaseException):
        pass
    monkeypatch.setattr(MailService, "_smtp_send", lambda self, m, rc, before=None: (_ for _ in ()).throw(Stopped()))
    qid = queue(mail)
    with pytest.raises(Stopped):
        mail.release(qid)
    assert mail.outbox.uncertain() == []                                    # still under way as far as this process knows
    again = Outbox(mail.s.data_dir, 3600, 5)
    assert again.pending() == [] and [u["title"] for u in again.uncertain()] == ["Hello"]


def test_a_saved_draft_is_not_saved_a_second_time(mail, monkeypatch):
    wired(monkeypatch, LOST[0])
    uid = mail.fake.add("Drafts", draft_bytes(), (b"\\Draft",))
    with pytest.raises(SendUnknown, match="It is in Drafts"):
        mail.release(mail.send_draft(uid, uidvalidity=7)["outbox_id"])
    assert mail.fake.folders["Drafts"] == [uid]


def test_the_owner_is_told_even_if_the_mailbox_cannot_be_reached(mail, monkeypatch):
    wired(monkeypatch, LOST[0])
    qid = queue(mail)
    monkeypatch.setattr(mail.fake, "append", lambda *a, **kw: (_ for _ in ()).throw(OSError("offline")))
    with pytest.raises(SendUnknown) as e:
        mail.release(qid)
    assert "Drafts" not in str(e.value) and mail.outbox.pending() == [] and len(mail.outbox.uncertain()) == 1


def test_the_note_goes_away_after_three_days(mail, monkeypatch):
    wired(monkeypatch, LOST[0])
    with pytest.raises(SendUnknown):
        mail.release(queue(mail))
    next(iter(mail.outbox._uncertain.values()))["at"] = time.time() - 4 * 86400
    assert mail.outbox.uncertain() == []


def test_trouble_after_the_send_never_puts_it_back(mail, monkeypatch):
    conn, qid = wired(monkeypatch, None), queue(mail)

    @contextlib.contextmanager
    def imap(self, **kw):
        yield mail.fake
        raise MailError("the mailbox connection broke while it was being put away")
    monkeypatch.setattr(MailService, "imap", imap)
    assert mail.release(qid)["status"] == "sent"
    assert conn.accepted == 1 and mail.outbox.pending() == [] and mail.outbox.uncertain() == []


# ------------------------------------------------------------------ what the owner sees
@pytest.mark.parametrize("dashboard", ["true", "false"])
async def test_the_page_tells_the_owner(web, monkeypatch, dashboard):  # noqa: F811
    app, mcp, *_ = web(DASHBOARD=dashboard)
    wired(monkeypatch, LOST[0])
    await mcp._tool_manager.get_tool("mail_send_message").run({"to": ["bob@example.org"], "subject": "Lunch", "body": "Noon"}, None)
    async with client(app) as c:
        if dashboard == "true":
            token = await signed_in(c)
            page = (await c.get("/dashboard/approvals")).text
            form = {"csrf": token, "kind": "mail", "action": "approve", **dict(re.findall(r'name="(id|sha)" value="([^"]+)"', page))}
            text = (await c.post("/dashboard/approvals/act", data=form, headers=SAME)).text
            later = (await c.get("/dashboard")).text
            activity = (await c.get("/dashboard/activity")).text
            assert "got no clear answer while sending email “Lunch”" in activity and "could not send" not in activity
        else:
            page = (await c.post("/outbox", data={"password": "correct-horse-battery"})).text
            approve = next(f for f in page.split("<form")[1:] if 'value="approve"' in f)
            form = dict(re.findall(r'name="(id|kind|action|exp|tok)" value="([^"]*)"', approve))
            text = (await c.post("/outbox/act", data=form)).text
            later = (await c.post("/outbox", data={"password": "correct-horse-battery"})).text
        assert "may or may not have gone out" in text and "still waiting" not in text and "still queued" not in text
        assert "“Lunch” to bob@example.org may or may not have gone out" in later


async def test_the_page_gives_the_time_in_the_owners_time_zone(web, monkeypatch):  # noqa: F811
    from icloud_mcp.approvals import uncertain_notes
    _, mcp, *_ = web()                                                       # DEFAULT_TIMEZONE is Europe/Berlin
    mail = mcp._icloud_dashboard.sources["mail"].mail
    monkeypatch.setattr(mail.outbox, "uncertain", lambda: [{"id": "x", "at": 1798020000.0, "title": "", "to": ["bob@example.org"]}])
    assert uncertain_notes(mail)[0].startswith("“(no subject)” to bob@example.org may or may not have gone out: sending was interrupted on 23 Dec, 11:00.")


async def test_the_page_names_a_recipient_the_server_refused(web, monkeypatch):  # noqa: F811
    from icloud_mcp.approvals import sent_line
    app, mcp, *_ = web()
    wired(monkeypatch, {"carol@example.org": (550, b"no such user")})
    await mcp._tool_manager.get_tool("mail_send_message").run({"to": ["bob@example.org", "carol@example.org"], "subject": "Lunch", "body": "Noon"}, None)
    async with client(app) as c:
        token = await signed_in(c)
        page = (await c.get("/dashboard/approvals")).text
        form = {"csrf": token, "kind": "mail", "action": "approve", **dict(re.findall(r'name="(id|sha)" value="([^"]+)"', page))}
        assert (await c.post("/dashboard/approvals/act", data=form, headers=SAME)).status_code == 303
        text = (await c.get("/dashboard/approvals")).text
    assert "Sent to bob@example.org. The mail server refused carol@example.org (550 no such user)" in text
    assert sent_line({"recipients": ["a@example.org"], "refused": {"a@example.org": [550, b"no"]}}).startswith("to nobody. The mail server refused a@")


# ------------------------------------------------------------------ the queue file
@pytest.fixture
def full_disk(monkeypatch):
    def fail(self):
        raise OSError(28, "No space left on device")
    return lambda: monkeypatch.setattr(Outbox, "_save", fail)


def test_nothing_changes_when_the_queue_cannot_be_saved(mail, monkeypatch, full_disk):
    conn, qid = wired(monkeypatch, None), queue(mail)
    full_disk()
    for change in (lambda: mail.release(qid), lambda: mail.outbox.claim(qid), lambda: mail.outbox.add(b"another", ["bob@example.org"])):
        with pytest.raises(OSError):
            change()
    assert [q.id for q in mail.outbox.pending()] == [qid] and mail.outbox.uncertain() == [] and conn.accepted == 0


def test_a_send_that_worked_is_reported_even_if_the_queue_cannot_be_saved(mail, monkeypatch, full_disk):
    qid = queue(mail)
    monkeypatch.setattr(MailService, "_smtp_send", lambda self, m, rc, before=None: full_disk() or {})
    assert mail.release(qid)["status"] == "sent" and mail.outbox.pending() == [] and mail.outbox.uncertain() == []
    assert Outbox(mail.s.data_dir, 3600, 5).pending() == []                # after a restart it is not offered again either


@pytest.mark.parametrize("content", ["[]", "7", '{"items": 3}', '{"items": [], "uncertain": {}}', '{"items": [{"id"', ""])
def test_a_damaged_queue_file_is_kept_and_does_not_stop_the_server(tmp_path, caplog, content):
    (tmp_path / "outbox.json").write_text(content)
    box = Outbox(str(tmp_path), 3600, 5)
    assert box.pending() == [] and (tmp_path / "outbox.damaged").read_text() == content and "could not be read" in caplog.text


def test_one_damaged_entry_does_not_take_the_others_with_it(tmp_path):
    box = Outbox(str(tmp_path), 3600, 5)
    keep, bad = box.add(b"one", ["a@example.org"]), box.add(b"two", ["b@example.org"])
    data = json.loads(box.path.read_text())
    next(i for i in data["items"] if i["id"] == bad.id)["expires_at"] = "tomorrow"
    data["items"].append("nonsense")
    data["uncertain"] = [{"id": "x"}, {"id": "z", "at": float("inf"), "title": "", "to": []}, {"id": "y", "at": time.time(), "title": "Lunch", "to": ["a@example.org"]}]
    box.path.write_text(json.dumps(data))
    again = Outbox(str(tmp_path), 3600, 5)
    assert [q.id for q in again.pending()] == [keep.id] and [u["id"] for u in again.uncertain()] == ["y"]
