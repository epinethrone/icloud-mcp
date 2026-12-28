"""An attachment can name its source (drive_path, from_mail), and reaches only what the matching tool can."""
import asyncio
import base64
import dataclasses

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import test_oauth_flow as T
from icloud_mcp.bridge import MacBridge
from icloud_mcp.config import Settings
from icloud_mcp.mail import MailService
from icloud_mcp.server import create_server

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
