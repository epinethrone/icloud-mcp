"""The owner approves what the page shows, so every part of a queued message has to be on it."""
import base64
import email
from email import policy
from email.message import EmailMessage

import pytest

from icloud_mcp.approvals import as_shown
from icloud_mcp.mail import MailService, _attach, build_forward, list_attachments
from test_dashboard import client as dashboard_client, signed_in, web as dashboard_web  # noqa: F401
from test_outbox import PASSWORD, client, env, send, web  # noqa: F401

SECRET = base64.b64encode(b"private data").decode()


def disguised(content_type):
    return {"filename": "notes.bin", "content_type": content_type, "content_base64": SECRET}


@pytest.mark.parametrize("content_type", ["multipart/alternative", "Multipart/Alternative ", "multipart/mixed", "message/rfc822",
                                          "message/partial", "multipart/mixed; boundary=x", "nonsense", "/"])
def test_an_attachment_is_never_sent_as_message_structure(content_type):
    msg = EmailMessage()
    msg.set_content("Yes, confirmed")
    _attach(msg, disguised(content_type), 1000)
    parsed = email.message_from_bytes(msg.as_bytes(), policy=policy.default)
    assert [(a["filename"], a["content_type"], a["size"]) for a in list_attachments(parsed)] == \
        [("notes.bin", "application/octet-stream", 12)]


def test_an_ordinary_type_is_kept():
    msg = EmailMessage()
    msg.set_content("See attached")
    _attach(msg, disguised("image/svg+xml"), 1000)
    _attach(msg, disguised("Text/CSV; charset=utf-8"), 1000)
    assert [a["content_type"] for a in list_attachments(msg)] == ["image/svg+xml", "text/csv"]


async def test_the_outbox_page_lists_a_disguised_attachment(web):  # noqa: F811
    app, _, mail, _, _ = web
    send(mail, body="Yes, confirmed", attachments=[disguised("multipart/alternative")])
    async with client(app) as c:
        page = (await c.post("/outbox", data={"password": PASSWORD})).text
    assert "Attachments:" in page and "notes.bin" in page and "12 bytes" in page


async def test_the_dashboard_lists_a_disguised_attachment(dashboard_web):  # noqa: F811
    app, mcp, _, _ = dashboard_web()
    send(mcp._icloud_dashboard.sources["mail"].mail, body="Yes, confirmed", attachments=[disguised("multipart/alternative")])
    async with dashboard_client(app) as c:
        await signed_in(c)
        page = (await c.get("/dashboard/approvals")).text
    assert "notes.bin (application/octet-stream, 12 bytes)" in page


def stored(env, raw):  # noqa: F811
    """What the owner sees for a message the server did not build itself, such as a saved draft."""
    mail = MailService(env[0])
    return mail.describe_queued(mail.outbox.add(raw, ["bob@example.org"], None), {})


def test_parts_of_a_stored_draft_are_all_accounted_for(env):  # noqa: F811
    raw = (b"From: me@icloud.com\r\nTo: bob@example.org\r\nSubject: x\r\nMIME-Version: 1.0\r\n"
           b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
           b"--b\r\nContent-Type: text/plain\r\n\r\nshown\r\n"
           b"--b\r\nContent-Type: text/plain\r\n\r\nsecond inline text\r\n"
           b"--b\r\nContent-Type: multipart/alternative\r\n\r\nno boundary, so this is a leaf\r\n"
           b"--b--\r\n")
    d = stored(env, raw)
    assert d["body"].startswith("shown") and "second inline text" in d["body"]
    assert sorted(a["content_type"] for a in d["attachments"]) == ["multipart/alternative", "text/plain"]


def test_hidden_characters_in_a_second_text_part_are_noticed(env):  # noqa: F811
    raw = (b'To: bob@example.org\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b"\r\n\r\n'
           b"--b\r\nContent-Type: text/plain\r\n\r\nshown\r\n--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n"
           + "b\U000e0041".encode() + b"\r\n--b--\r\n")
    assert as_shown(stored(env, raw))["hidden_characters"]


def test_a_file_keeps_its_charset_and_calendar_method():
    msg = EmailMessage()
    msg.set_content("See attached")
    _attach(msg, disguised('text/plain; charset="iso-8859-1"; note=hidden'), 1000)
    _attach(msg, disguised("text/calendar; method=REQUEST"), 1000)
    parts = list(email.message_from_bytes(msg.as_bytes(), policy=policy.default).iter_attachments())
    assert [dict(p["content-type"].params) for p in parts] == [{"charset": "iso-8859-1"}, {"method": "REQUEST"}]


def test_a_forwarded_part_is_not_sent_as_message_structure():
    raw = (b"From: a@example.org\r\nSubject: x\r\nMIME-Version: 1.0\r\n" b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
           b"--b\r\nContent-Type: text/plain\r\n\r\nshown\r\n--b\r\nContent-Type: multipart/alternative\r\n\r\nno boundary\r\n--b--\r\n")
    original = email.message_from_bytes(raw, policy=policy.default)
    msg = build_forward(original, sender=("Me", "me@icloud.com"), to=[("", "bob@example.org")])
    assert [a["content_type"] for a in list_attachments(email.message_from_bytes(msg.as_bytes(), policy=policy.default))] == \
        ["application/octet-stream"]


def test_a_normal_message_lists_nothing_extra(env):  # noqa: F811
    msg = EmailMessage()
    msg["To"] = "bob@example.org"
    msg.set_content("plain")
    msg.add_alternative("<p>html</p>", subtype="html")
    assert stored(env, msg.as_bytes())["attachments"] == []
