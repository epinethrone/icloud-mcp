"""A tool refuses an argument it does not have, instead of dropping it and doing something else."""
import asyncio
import dataclasses

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import test_oauth_flow as T
from icloud_mcp.cal import CalendarService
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


@pytest.mark.parametrize("tool, args, hint", [
    ("calendar_delete_event", {"uid": "u1", "occurrence": "2026-12-30"}, "did you mean 'occurrence_start'"),
    ("mail_send_message", {"to": ["a@example.org"], "subject": "x", "body": "y", "is_draft": True}, "did you mean 'draft'"),
])
def test_an_argument_the_tool_does_not_have_is_refused_and_nothing_runs(s, monkeypatch, tool, args, hint):
    ran = []
    monkeypatch.setattr(CalendarService, "delete_event", lambda *a, **k: ran.append(a))
    monkeypatch.setattr(MailService, "send", lambda *a, **k: ran.append(a))
    with pytest.raises(ToolError, match="Nothing was done") as e:
        call(create_server(s)[0], tool, args)
    assert hint in str(e.value) and ran == []


def test_an_unknown_tool_names_the_nearest(s):
    with pytest.raises(ToolError, match="mail_search_messages"):
        call(create_server(s)[0], "mail_search_message", {})
