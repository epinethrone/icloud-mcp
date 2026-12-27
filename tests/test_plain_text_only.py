"""MAIL_PLAIN_TEXT_ONLY: no message or draft leaves with an HTML version, whatever tool wrote it."""
import dataclasses
import email
from email import policy

import pytest

from icloud_mcp.mail import MailError, MailService
from test_drafts_and_folders import env  # noqa: F401

HTML_MAIL = (b"From: Sam <sam@example.com>\r\nTo: me@icloud.com\r\nSubject: Question\r\nMessage-ID: <1@example.org>\r\nMIME-Version: 1.0\r\n"
             b"Content-Type: text/html; charset=utf-8\r\n\r\n<p>Can you <b>help</b>?</p>\r\n")


@pytest.fixture
def plain(env):  # noqa: F811
    svc, imap, sent = env
    return MailService(dataclasses.replace(svc.s, plain_text_only=True, require_approval=True, allow_send=True)), imap, sent


def types(raw):
    return [p.get_content_type() for p in email.message_from_bytes(raw, policy=policy.default).walk()]


@pytest.mark.parametrize("draft", [False, True])
@pytest.mark.parametrize("make", [
    lambda m, uid, d: m.send(to=["sam@example.com"], subject="Hi", body="Hi", body_html="<p>other</p>", draft=d),
    lambda m, uid, d: m.reply("INBOX", uid, "Yes", body_html="<p>other</p>", draft=d),
    lambda m, uid, d: m.forward("INBOX", uid, ["sam@example.com"], note_html="<p>other</p>", draft=d),
], ids=["send", "reply", "forward"])
def test_html_is_refused(plain, make, draft):
    mail, imap, _ = plain
    uid = imap.add("INBOX", HTML_MAIL)
    before = len(imap.msgs)
    with pytest.raises(MailError, match="plain text only"):
        make(mail, uid, draft)
    assert mail.outbox.pending() == [] and len(imap.msgs) == before


def test_an_html_message_is_forwarded_as_text(plain):
    mail, imap, _ = plain
    mail.forward("INBOX", imap.add("INBOX", HTML_MAIL), ["sam@example.com"])
    raw = mail.outbox.pending()[0].raw
    assert types(raw) == ["text/plain"] and b"Can you **help**?" in raw


def test_changing_a_draft_with_html_leaves_only_its_text(plain):
    mail, imap, _ = plain
    r = mail.update_draft(imap.add("Drafts", HTML_MAIL, flags=(b"\\Draft",)), subject="Changed")
    assert types(imap.msgs[("Drafts", r["uid"])][0]) == ["text/plain"]


def test_what_was_queued_before_the_setting_is_not_sent(env, plain):  # noqa: F811
    svc, _, sent = env
    before = MailService(dataclasses.replace(svc.s, require_approval=True, allow_send=True))
    qid = before.send(to=["sam@example.com"], subject="Hi", body="Hi", body_html="<p>other</p>")["outbox_id"]
    mail = MailService(plain[0].s)
    with pytest.raises(MailError, match="plain text only"):
        mail.release(qid)
    assert sent == [] and len(mail.outbox.pending()) == 1


HEAD = b"From: Me <me@icloud.com>\r\nTo: Sam <sam@example.com>\r\nSubject: Report\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=B\r\n\r\n"
TEXT = b"--B\r\nContent-Type: text/plain\r\n\r\nSee attached.\r\n"


@pytest.mark.parametrize("part, refused", [
    (b"Content-Type: application/pdf\r\nContent-Disposition: attachment; filename=r.pdf\r\n\r\n%PDF\r\n--B\r\nContent-Type: text/html\r\n\r\n<b>other</b>", True),
    (b"Content-Type: text/html\r\nContent-Disposition: inline; filename=r.html\r\n\r\n<b>other</b>", True),
    (b"Content-Type: text/html\r\nContent-Disposition: attachment; filename=r.html\r\n\r\n<b>other</b>", False),
], ids=["html-after-a-file", "html-shown-in-the-message", "html-file"])
def test_html_counts_wherever_it_stands_but_not_as_a_file(plain, part, refused):
    mail, imap, _ = plain
    uid = imap.add("Drafts", HEAD + TEXT + b"--B\r\n" + part + b"\r\n--B--\r\n", flags=(b"\\Draft",))
    if refused:
        with pytest.raises(MailError, match="plain text only"):
            mail.send_draft(uid)
        assert mail.outbox.pending() == []
    else:
        assert mail.send_draft(uid)["outbox_id"]
