"""An attachment can name its source (drive_path, from_mail), and reaches only what the matching tool can."""
import asyncio
import base64
import dataclasses

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import test_oauth_flow as T
from icloud_mcp import callctx, server
from icloud_mcp.bridge import MacBridge
from icloud_mcp.config import Settings
from icloud_mcp.mail import MailError, MailService
from icloud_mcp.server import create_server
from test_partial_fetch import svc  # noqa: F401  (the fixture: a mailbox whose UIDVALIDITY is 9)

@pytest.fixture
def s(tmp_path, monkeypatch):
    for k, v in dict(ICLOUD_USERNAME="me@icloud.com", ICLOUD_APP_PASSWORD="aaaa-bbbb-cccc-dddd", MCP_PUBLIC_URL=T.BASE,
                     MCP_OWNER_PASSWORD=T.PASSWORD, DATA_DIR=str(tmp_path)).items():
        monkeypatch.setenv(k, v)
    return dataclasses.replace(Settings.from_env(), enable_drive=True, bridge_token="t" * 40)


def call(mcp, name, args):
    return asyncio.run(mcp.call_tool(name, args))


def call(mcp, name, args):
    return asyncio.run(mcp.call_tool(name, args))


def test_a_misspelled_attachment_field_is_refused(s, monkeypatch):
    ran = []
    monkeypatch.setattr(MailService, "send", lambda *a, **k: ran.append(a))
    with pytest.raises(Exception, match="data_base64"):
        call(create_server(s)[0], "mail_send_message", {"to": ["a@example.org"], "subject": "x", "body": "y",
                                                        "attachments": [{"filename": "a.pdf", "data_base64": "AAAA"}]})
    assert ran == []


MSG = {"to": ["a@example.org"], "subject": "x", "body": "y"}


def sent_with(s, monkeypatch, attachment, drive=None):
    got = {}
    monkeypatch.setattr(MailService, "send", lambda self, **k: got.update(k) or {"status": "sent"})
    monkeypatch.setattr(MailService, "attachment_file", lambda self, folder, uid, index, uidvalidity=None: {
        "filename": "q3.pdf", "content_type": "application/pdf", "content_base64": base64.b64encode(f"{folder}{uid}{index}{uidvalidity}".encode()).decode()})
    monkeypatch.setattr(MacBridge, "call", lambda self, op, args=None, **k: got.setdefault("op", (op, args)) and drive)
    call(create_server(s)[0], "mail_send_message", {**MSG, "attachments": [attachment]})
    return got


def test_a_file_named_by_reference_is_attached_with_its_own_name(s, monkeypatch):
    got = sent_with(s, monkeypatch, {"from_mail": {"folder": "INBOX", "uid": 7, "index": 1, "uidvalidity": 9}})
    assert got["attachments"] == [{"filename": "q3.pdf", "content_type": "application/pdf", "content_base64": base64.b64encode(b"INBOX719").decode()}]
    got = sent_with(s, monkeypatch, {"drive_path": "Documents/CV.pdf", "filename": "cv-2026.pdf"},
                    {"name": "CV.pdf", "mime_type": "application/pdf", "data_base64": "JVBERi0="})
    assert got["op"][0] == "drive_get_file" and got["op"][1]["path"] == "Documents/CV.pdf"
    assert got["attachments"] == [{"filename": "cv-2026.pdf", "content_type": "application/pdf", "content_base64": "JVBERi0="}]


def test_a_reference_reaches_only_what_its_tool_can(s, monkeypatch):
    with pytest.raises(ToolError, match="drive_get_file is off"):
        sent_with(dataclasses.replace(s, enable_drive=False, bridge_token=""), monkeypatch, {"drive_path": "Documents/CV.pdf"})
    with pytest.raises(ToolError, match="one source"):
        sent_with(s, monkeypatch, {"drive_path": "a", "content_base64": "AAAA", "filename": "a"})
    with pytest.raises(ToolError, match="could not be attached yet"):
        sent_with(s, monkeypatch, {"drive_path": "a"}, {"downloading": True, "message": "still downloading"})
    with pytest.raises(ToolError, match="needs a filename"):
        sent_with(s, monkeypatch, {"content_base64": "AAAA"})


def test_a_read_by_reference_is_logged_as_the_tool_itself_would_be_also_when_it_fails(s, monkeypatch):
    def attachment(self, folder, uid, index, uidvalidity=None):
        if uid == 99:
            raise MailError("No message with uid 99 in 'INBOX'.")
        callctx.opened("Quarterly figures")
        return {"filename": "q3.pdf", "content_type": "application/pdf", "content_base64": "JVBERi0="}
    monkeypatch.setattr(MailService, "send", lambda self, **k: {"status": "sent"})
    monkeypatch.setattr(MailService, "attachment_file", attachment)
    monkeypatch.setattr(MailService, "get_attachment", attachment)
    mcp = create_server(dataclasses.replace(s, audit_reads=True))[0]
    for uid in (7, 99):
        where = {"folder": "INBOX", "uid": uid, "index": 0}
        for tool, args in (("mail_get_attachment", where), ("mail_send_message", {**MSG, "attachments": [{"from_mail": where}]})):
            try:
                call(mcp, tool, args)
            except ToolError:
                assert uid == 99
    kept = [{k: v for k, v in e.items() if k in ("action", "ok", "summary", "details", "error")} for e in server._audit.reads.entries()]
    assert len(kept) == 4 and kept[0] == kept[1] and kept[2] == kept[3]
    assert not kept[0]["ok"] and "Quarterly figures" in kept[2]["summary"]


def test_a_reference_from_before_the_folder_was_renumbered_is_refused(svc, s, monkeypatch):  # noqa: F811
    _, _, _, pdf = svc
    sent = []
    monkeypatch.setattr(MailService, "send", lambda self, **k: sent.append(k["attachments"]) or {"status": "sent"})
    mcp = create_server(s)[0]

    def attach(uidvalidity):
        call(mcp, "mail_send_message", {**MSG, "attachments": [{"from_mail": {"folder": "INBOX", "uid": 1, "index": 1, "uidvalidity": uidvalidity}}]})
    attach(9)
    assert [(a["filename"], base64.b64decode(a["content_base64"])) for a in sent.pop()] == [("report.pdf", pdf)]
    with pytest.raises(ToolError, match="out of date"):
        attach(8)
    assert sent == []
