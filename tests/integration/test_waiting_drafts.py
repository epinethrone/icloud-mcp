"""DRAFT_WHILE_WAITING against a real IMAP server and SMTP sink: the waiting message and its draft are never both used."""
import email
import threading
import time
from email import policy

import pytest
from imapclient import IMAPClient

from icloud_mcp.config import Settings
from icloud_mcp.mail import DraftGone, MailError, MailService
from icloud_mcp.mailbulk import bulk_action
from test_local_stack import ENV, SINK, pytestmark, raw, seed  # noqa: F401


@pytest.fixture
def mail(tmp_path, monkeypatch):
    for k, v in {**ENV, "SEND_REQUIRES_APPROVAL": "true", "DRAFT_WHILE_WAITING": "true", "DATA_DIR": str(tmp_path)}.items():
        monkeypatch.setenv(k, v)
    seed([("INBOX", raw(From="Alice <alice@example.org>", To="test@icloud.test", Subject="Question", Message_ID="<q@example.org>", body="Can you help?"), ())])
    return MailService(Settings.from_env())


def queue(mail):
    r = mail.send(to=["bob@example.org"], subject="Plan", body="First text")
    assert r["status"] == "queued_for_owner_approval"
    return r


def in_mail_app(folder, do):
    """What the owner does in a mail app, on a connection of its own."""
    with IMAPClient("127.0.0.1", port=1143, ssl=False) as c:
        c.login("test", "testpass")
        c.select_folder(folder)
        return do(c)


def counts(mail):
    return tuple(mail.search(f)["total_matches"] for f in ("Drafts", "Sent", "Trash"))


def test_a_waiting_reply_is_changed_and_approved(mail):
    before = set(SINK.glob("*.eml"))
    r = mail.reply("INBOX", mail.search("INBOX")["messages"][0]["uid"], "Yes")
    assert r["status"] == "queued_for_owner_approval" and counts(mail) == (1, 0, 0)
    r = mail.update_draft(r["draft"]["uid"], uidvalidity=r["draft"]["uidvalidity"], body="Yes, gladly")
    assert r["status"] == "queued_for_owner_approval" and counts(mail) == (1, 0, 1) and len(mail.outbox.pending()) == 1
    assert set(SINK.glob("*.eml")) == before                          # nothing has left yet
    out = mail.release(r["outbox_id"])
    assert out["draft_moved_to_trash"] is True and out["original_marked_answered"] is True and "warning" not in out
    assert counts(mail) == (0, 1, 2)
    (eml,) = set(SINK.glob("*.eml")) - before
    wire = email.message_from_bytes(eml.read_bytes(), policy=policy.default)
    assert wire["In-Reply-To"] == "<q@example.org>" and "Yes, gladly" in wire.get_content()


@pytest.mark.parametrize("expunged", [True, False], ids=["gone", "only flagged deleted"])
def test_a_draft_the_owner_deleted_cancels_the_waiting_message(mail, expunged):
    before, r = set(SINK.glob("*.eml")), queue(mail)
    in_mail_app("Drafts", lambda c: (c.delete_messages([r["draft"]["uid"]]), expunged and c.expunge()))
    if expunged:                                                      # so soon it could also be a draft that is slow to show up
        with pytest.raises(MailError, match="Try again in half a minute"):
            mail.release(r["outbox_id"])
        mail.outbox.pending()[0].created_at -= 31
    with pytest.raises(DraftGone):
        mail.release(r["outbox_id"])
    assert set(SINK.glob("*.eml")) == before and mail.outbox.pending() == [] and counts(mail)[1] == 0


def test_discarding_moves_the_draft_to_trash(mail):
    r = queue(mail)
    assert mail.discard(r["outbox_id"]) == "Its draft is in Trash."
    assert counts(mail) == (0, 0, 1) and mail.outbox.pending() == []


def test_a_message_sent_from_a_mail_app_that_left_the_draft_behind_is_not_sent_again(mail):
    before, r = set(SINK.glob("*.eml")), queue(mail)
    draft = email.message_from_bytes(mail.outbox.pending()[0].raw, policy=policy.default)
    copy = raw(From="Test User <test@icloud.test>", To="Bob <bob@example.org>", Subject="Plan", Message_ID="<0A1B2C3D-4E5F@example.org>",
               body=draft.get_content())
    in_mail_app("Sent Messages", lambda c: c.append("Sent Messages", copy.as_bytes(policy=policy.SMTP)))
    assert counts(mail) == (1, 1, 0)
    with pytest.raises(DraftGone, match="already sent it from Mail"):
        mail.release(r["outbox_id"])
    assert set(SINK.glob("*.eml")) == before and mail.outbox.pending() == [] and counts(mail) == (0, 1, 1)


def test_a_copy_put_in_sent_before_does_not_cancel_the_message(mail):
    """An agent files a look-alike in Sent and queues the same message right after: only what comes after the queueing counts."""
    before = set(SINK.glob("*.eml"))
    seed([("INBOX", raw(From="Test User <test@icloud.test>", To="bob@example.org", Subject="Plan", Message_ID="<look-alike@example.org>",
                        body="First text"), ())])
    (found,) = mail.search("INBOX", subject="Plan")["messages"]
    mail.move("INBOX", [found["uid"]], "Sent")
    r = queue(mail)
    assert mail.drop_dealt_with() == [] and not mail.sent_similar(r["outbox_id"]) and counts(mail) == (1, 1, 0)
    assert mail.release(r["outbox_id"])["status"] == "sent" and len(set(SINK.glob("*.eml")) - before) == 1


def test_the_server_notices_by_itself_what_was_sent_from_a_mail_app(mail):
    r = queue(mail)
    in_mail_app("Drafts", lambda c: c.move([r["draft"]["uid"]], "Sent Messages"))
    mail.look_by_itself(time.monotonic())
    assert mail.outbox.pending() == [] and counts(mail) == (0, 1, 0)


def test_nor_while_it_is_being_queued(mail):
    """The next uid in Drafts is no secret. An agent asks to delete it, over and over, while the message is queued."""
    for _ in range(5):
        uid = in_mail_app("Drafts", lambda c: c.folder_status("Drafts", ["UIDNEXT"])[b"UIDNEXT"])
        said, stop = [], threading.Event()

        def delete():
            while not stop.is_set() and not said:
                try:
                    mail.delete("Drafts", [uid])
                except MailError as e:
                    said.append(str(e))
        agent = threading.Thread(target=delete)
        agent.start()
        try:
            r = queue(mail)
        finally:
            agent.join(2)
            stop.set()
            agent.join(30)
        assert r["draft"]["uid"] == uid and "waits for the owner's approval" in said[0] and counts(mail)[0] == 1
        mail.discard(r["outbox_id"])


def test_an_agent_cannot_cancel_a_waiting_message_through_its_draft(mail):
    r = queue(mail)
    uid, uv = r["draft"]["uid"], r["draft"]["uidvalidity"]
    for change in (lambda: mail.move("Drafts", [uid], "Archive", uidvalidity=uv), lambda: mail.move("Drafts", [uid], "Sent", uidvalidity=uv),
                   lambda: mail.delete("Drafts", [uid], uidvalidity=uv), lambda: bulk_action(mail, "Drafts", "trash", subject="Plan")):
        with pytest.raises(MailError, match="waits for the owner's approval"):
            change()
    assert counts(mail) == (1, 0, 0) and mail.release(r["outbox_id"])["status"] == "sent"
