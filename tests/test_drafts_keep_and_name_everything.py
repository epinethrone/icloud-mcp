"""A changed draft and a forwarded message keep their files as they came, and the approval page names everyone a message goes to."""
import base64
import email
from email import policy

import pytest

from icloud_mcp.mail import DRAFT, MailError, attachment_bytes, build_forward, iter_attachment_parts
from test_draft_while_waiting import mail  # noqa: F401
from test_drafts_and_folders import env  # noqa: F401

HEAD = b"From: Me <me@icloud.com>\r\nTo: Sam <sam@example.com>\r\nSubject: Files\r\nMessage-ID: <1@example.org>\r\nMIME-Version: 1.0\r\n"
MAIL = b"From: Bob <bob@example.org>\r\nTo: me@icloud.com\r\nSubject: =?utf-8?q?Caf=C3=A9?=\r\n\r\nCan you help?\r\n"
NOTE = "Grüße".encode("latin-1")
FILES = (HEAD + b"Content-Type: multipart/mixed; boundary=B\r\n\r\n--B\r\nContent-Type: text/plain\r\n\r\nSee the files.\r\n"
         b"--B\r\nContent-Type: message/rfc822\r\nContent-Disposition: attachment; filename=question.eml\r\n\r\n" + MAIL
         + b"\r\n--B\r\nContent-Type: text/plain; charset=iso-8859-1\r\nContent-Transfer-Encoding: base64\r\n"
         b"Content-Disposition: attachment; filename=note.txt\r\n\r\n" + base64.b64encode(NOTE) + b"\r\n--B--\r\n")
# Read as it is, this Cc is the one address "kim@example.net, é lee"@example.org. Written out and read again, it is two.
CRAFTED = HEAD + b'Cc: "=?utf-8?q?kim=40example=2Enet=2C?= \xc3\xa9" lee@example.org\r\n\r\nHi'
EVERYONE = {"sam@example.com", "kim@example.net", '"é lee"@example.org'}


def parse(raw):
    return email.message_from_bytes(raw, policy=policy.default)


def check_files(raw):
    question, note = iter_attachment_parts(parse(raw))
    assert (question.get_filename(), question.get_content_type(), attachment_bytes(question)) == ("question.eml", "message/rfc822", MAIL)
    assert (note.get_filename(), note.get_content_charset(), attachment_bytes(note)) == ("note.txt", "iso-8859-1", NOTE)


def test_changing_a_draft_keeps_its_files(env):  # noqa: F811
    svc, imap, _ = env
    r = svc.update_draft(imap.add("Drafts", FILES, (DRAFT,)), subject="Changed")
    check_files(imap.msgs[("Drafts", r["uid"])][0])


def test_forwarding_keeps_them_too():
    check_files(build_forward(parse(FILES), sender=("Me", "me@icloud.com"), to=[("", "sam@example.com")]).as_bytes(policy=policy.SMTP))


def test_a_kept_file_counts_against_the_size_limit(env):  # noqa: F811
    svc, imap, _ = env
    object.__setattr__(svc.s, "max_attachment_bytes", 10)
    uid = imap.add("Drafts", FILES, (DRAFT,))
    with pytest.raises(MailError, match="question.eml.*MAX_ATTACHMENT_BYTES"):
        svc.update_draft(uid, subject="Changed")
    assert imap.folders["Drafts"] == [uid]


def test_the_page_names_everyone_a_crafted_draft_goes_to(mail):  # noqa: F811
    item = mail.send_draft(mail.fake.add("Drafts", CRAFTED, (DRAFT,)))["outbox_id"]
    assert set(mail.describe_queued(mail.outbox.pending()[0])["envelope_recipients"]) == EVERYONE
    mail.release(item)
    assert set(mail.sent[0][1]) == EVERYONE


def test_a_message_that_waits_with_other_recipients_than_the_page_named_is_not_sent(mail):  # noqa: F811
    q = mail.outbox.add(parse(CRAFTED).as_bytes(policy=policy.SMTP), ["sam@example.com", '"kim@example.net, é lee"@example.org'])   # as an older version did
    with pytest.raises(MailError, match="did not name"):
        mail.release(q.id)
    assert not mail.sent and [x.id for x in mail.outbox.pending()] == [q.id]
