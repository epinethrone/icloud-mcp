"""AUDIT_READS: one line for each tool call that only reads: where an agent looked, what it asked for and the subjects of the
messages it opened, and nothing else that came back."""
import asyncio
import contextlib
import json
import sys
import time
from pathlib import Path

import pytest

from icloud_mcp import server
from icloud_mcp.audit import AuditLog
from icloud_mcp.config import Settings
from icloud_mcp.keepalive import TICKER
from icloud_mcp.mail import MailError, MailService
from test_dashboard import client, signed_in, web  # noqa: F401  (the fixture)
from test_partial_fetch import SectionIMAP, rich_message

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
from tool_surface import EVERYTHING_ON  # noqa: E402


@pytest.fixture
def make(tmp_path, monkeypatch):
    """A server with every area on."""
    def build(**env):
        for k, v in dict(EVERYTHING_ON, ENABLE_PHOTOS="true", ENABLE_HEALTH="true", DATA_DIR=str(tmp_path), WARMUP_ON_START="false", **env).items():
            monkeypatch.setenv(k, v)
        return server.create_server(Settings.from_env())[0]
    return build


def call(mcp, name, **args):
    return asyncio.run(mcp.call_tool(name, args))


def test_off_by_default_and_nothing_is_written(make, tmp_path, monkeypatch):
    mcp = make()
    monkeypatch.setattr(MailService, "list_folders", lambda self: [])
    call(mcp, "mail_list_folders")
    assert not (tmp_path / "reads.jsonl").exists() and server._audit.entries() == []


def test_a_call_is_one_line_and_so_is_one_that_failed(make, tmp_path, monkeypatch):
    mcp = make(AUDIT_READS="true")

    def get_message(self, folder, uid, *a, **kw):
        if uid == 99:
            raise MailError("No message with uid 99 in 'INBOX'.")
        return {"text": "secret plans"}
    monkeypatch.setattr(MailService, "get_message", get_message)
    call(mcp, "mail_get_message", folder="INBOX", uid=12)
    with pytest.raises(Exception, match="uid 99"):
        call(mcp, "mail_get_message", folder="INBOX", uid=99)
    call(mcp, "icloud_get_time")
    failed, read = server._audit.reads.entries()                # the clock and the diagnostics read nothing of the owner's
    assert (read["action"], read["ok"], read["summary"]) == ("read.mail", True, "Read mail message in INBOX: uid 12")
    assert read["details"] == {"tool": "mail_get_message", "folder": "INBOX", "uid": 12}
    assert (failed["ok"], failed["summary"]) == (False, "Tried: read mail message in INBOX: uid 99")
    assert failed["details"]["error"] == "No message with uid 99 in 'INBOX'."
    assert "secret plans" not in (tmp_path / "reads.jsonl").read_text()
    assert server._audit.entries() == [] and server._audit.reads.verify()["ok"]      # the log of changes has nothing of it
    (tmp_path / "paused").write_text("")
    with pytest.raises(Exception, match="Paused by the owner"):
        call(mcp, "mail_get_message", folder="INBOX", uid=12)
    assert len(server._audit.reads.entries()) == 2              # refused before it looked anywhere, as for a write


def message(subject, n, parent=None):
    lines = [f"Message-ID: <{n}@example.org>", "From: Bob <bob@example.org>", "To: me@icloud.com", *([f"Subject: {subject}"] if subject else [])]
    return "\r\n".join([*lines, *([f"References: {parent}"] if parent else []), "", "secret plans"]).encode()


def test_an_opened_message_is_named_by_its_subject_and_nothing_else_is_kept(make, tmp_path, monkeypatch):
    fake = SectionIMAP({1: rich_message()[0], 2: message("Rent", 2), 3: message("Re: Rent", 3, "<2@example.org>"), 4: message("", 4),
                        **{n: message(f"No {n}", n) for n in range(11, 18)}})

    @contextlib.contextmanager
    def imap(self, fresh=False):
        yield fake
    monkeypatch.setattr(MailService, "imap", imap)
    monkeypatch.setattr(MailService, "resolve_folder", lambda self, c, name: {"sent": "Sent Messages"}.get(name.lower(), name))
    mcp = make(AUDIT_READS="true")
    lines = [
        ("mail_get_message", {"folder": "INBOX", "uid": 2}, "Read mail message in INBOX: “Rent” (uid 2)"),
        ("mail_get_message", {"folder": "INBOX", "uid": 4}, "Read mail message in INBOX: “(no subject)” (uid 4)"),
        ("mail_get_attachment", {"folder": "Sent", "uid": 1, "index": 0}, "Read mail attachment in Sent: “Q3” (uid 1)"),
        ("mail_extract_bookings", {"folder": "INBOX", "uid": 2}, "Read mail bookings in INBOX: “Rent” (uid 2)"),
        ("mail_get_messages", {"folder": "INBOX", "uids": [3, 2]}, "Read mail messages in INBOX: “Re: Rent”, “Rent”"),
        ("mail_get_messages", {"folder": "INBOX", "uids": list(range(11, 18))}, "Read mail messages in INBOX: “No 11”, “No 12”, “No 13”, “No 14”, “No 15” and 2 more"),
        ("mail_search_messages", {"folder": "INBOX", "text": "deposit"}, "Searched mail messages in INBOX: text “deposit”"),
    ]
    for name, args, _ in lines:
        call(mcp, name, **args)
    kept = list(reversed(server._audit.reads.entries()))
    assert [e["summary"] for e in kept] == [summary for *_, summary in lines]
    assert kept[5]["details"]["uids"] == list(range(11, 18)) and len(kept[5]["details"]["subjects"]) == 7 and "subjects" not in kept[6]["details"]
    fake.store = {n: fake.store[n] for n in (2, 3)}
    call(mcp, "mail_get_thread", folder="INBOX", uid=3)
    assert server._audit.reads.entries()[0]["summary"] == "Read mail thread in INBOX: “Rent”, “Re: Rent” (uid 3)"
    raw = (tmp_path / "reads.jsonl").read_text()
    assert not [x for x in ("secret plans", "Plain body", "bob@example.org", "anna@example.org", "chart.png", "iVBOR") if x in raw]


def test_a_subject_is_cleaned_like_the_result_and_only_goes_to_its_own_line(make):
    make(AUDIT_READS="true")
    server._audit_call("mail_get_message", {"folder": "INBOX", "uid": 5}, True, "{}", subjects=["Lu\u200bnch\u202e", "Lunch"])
    server._audit_call("mail_get_message", {"folder": "INBOX", "uid": 6}, True, "{}")
    other, lunch = server._audit.reads.entries()
    assert lunch["details"]["subjects"] == ["Lunch"] and other["summary"] == "Read mail message in INBOX: uid 6"


@pytest.mark.parametrize("name, args, summary", [
    ("mail_search_messages", {"folder": "INBOX", "from_address": "bob@example.org", "text": "rent", "since_hours": 24, "limit": 20, "unread_only": False},
     "Searched mail messages in INBOX: text “rent”, from “bob@example.org”, last 24 hours"),
    ("mail_search_messages", {"folder": "INBOX", "all_folders": True, "subject": "{Lunch}"}, "Searched mail messages in all folders: subject “{Lunch}”"),
    ("mail_get_messages", {"folder": "Archive", "uids": [3, 4]}, "Read mail messages in Archive: uid 3, 4"),
    ("mail_list_changes", {"folder": "INBOX", "since": "v2:INBOX:7:8:9"}, "Listed mail changes in INBOX"),
    ("mail_list_awaiting_reply", {"days": 14}, "Listed mail awaiting reply: 14 days"),
    ("calendar_list_events", {"start": "2026-12-01", "end": "2026-12-08", "calendar": "Work", "query": "dentist"},
     "Listed calendar events in Work: “dentist”, from 2026-12-01, until 2026-12-08"),
    ("contacts_get_contact", {"uid": "ABC"}, "Read contact"),
    ("reminders_list_reminders", {"list_name": "Groceries"}, "Listed reminders in Groceries"),
    ("notes_list_folders", {}, "Listed notes folders"),
    ("drive_read_file", {"path": "Documents/a.txt"}, "Read drive file “Documents/a.txt”"),
    ("drive_search_content", {"query": "rent", "path": "Documents"}, "Searched drive content in “Documents”: “rent”"),
    ("health_get_day", {"date": "2026-12-01", "metric": "heart_rate"}, "Read health day: heart_rate, 2026-12-01"),
    ("imessage_read_chat", {"chat_id": "+15550100"}, "Read iMessage chat: with +15550100"),
    ("photos_search_photos", {"place": "Lisbon"}, "Searched photos: place “Lisbon”"),
])
def test_the_line_reads_as_a_sentence_in_every_area(make, name, args, summary):
    make(AUDIT_READS="true")
    server._audit_call(name, args, True, "{}")
    assert server._audit.reads.entries()[0]["summary"] == summary


def test_no_read_tool_records_a_place_or_a_token_or_fails_on_an_odd_value(make, tmp_path):
    mcp = make(AUDIT_READS="true")
    reads = [t for t in mcp._tool_manager.list_tools() if t.name not in server._WRITE_TOOLS]
    assert len(reads) > 50
    for tool in reads:
        private = {k: f"private-{k}" for k in tool.parameters["properties"] if k in ("origin", "destination", "near") or k == "query" and tool.name.startswith("maps_")
                   or k == "since" and tool.name == "mail_list_changes"}
        server._audit_call(tool.name, private, False, error=f"Could not find {private}" if tool.name.startswith("maps_") else "")
        for odd in ({"a": 1}, [{"a": 1}], 3.5, object(), "", "{0}{x}", "one\u2028two"):
            server._audit_call(tool.name, dict.fromkeys(tool.parameters["properties"], odd), True)
    assert "private-" not in (tmp_path / "reads.jsonl").read_text()
    chain = server._audit.reads.verify()
    assert chain["ok"] and chain["entries"] == 8 * sum(not t.name.startswith("icloud_") for t in reads)


@pytest.mark.parametrize("env", [{"AUDIT_LOG": "false"}, {}, {"AUDIT_READS": "true"}], ids=["no log", "no reads", "both"])
def test_old_lines_go_every_hour_also_when_nothing_is_recorded(make, tmp_path, env):
    make(AUDIT_KEEP_DAYS="1", **env)
    now, logs = time.time(), (server._audit, server._audit.reads)
    for since, kept in ((3601, [now]), (3500, [now - 3 * 86400, now])):
        for log in logs:
            log.path.write_text("".join(json.dumps({"t": t, "action": "x"}) + "\n" for t in (now - 3 * 86400, now)))
            log._pruned_at = now - since
        TICKER.tick()
        assert [[json.loads(x)["t"] for x in log.path.read_text().splitlines()] for log in logs] == [kept, kept]


async def test_reads_have_their_own_filter_and_the_other_pages_do_not_change(web):  # noqa: F811
    app, *_ = web(AUDIT_READS="true")
    server._audit.record("tool.mail", actor="Claude", summary="Moved messages (1) to Archive")
    for _ in range(301):
        server._audit_call("mail_search_messages", {"folder": "INBOX", "text": "<b>rent"}, True, "{}")
    async with client(app) as c:
        await signed_in(c)
        for path in ("/dashboard", "/dashboard/activity", "/dashboard/activity?filter=agents", "/dashboard/activity.json"):
            page = (await c.get(path)).text
            assert "oved messages (1) to Archive" in page and "earched mail" not in page
        page = (await c.get("/dashboard/activity?filter=reads")).text
        assert "searched mail messages in INBOX: text “&lt;b&gt;rent”" in page and "<b>rent" not in page and "oved messages" not in page
        assert "301 entries, none changed" in page and "newest 300" in page
        r = await c.get("/dashboard/activity.json?filter=reads")
        assert len(r.json()) == 301 and 'filename="icloud-mcp-reads.json"' in r.headers["content-disposition"]


async def test_turned_off_the_page_shows_what_is_left_and_otherwise_nothing_new(web, tmp_path):  # noqa: F811
    app, *_ = web()
    async with client(app) as c:
        await signed_in(c)
        page = (await c.get("/dashboard/activity?filter=reads")).text
        assert ">All</a>" in page and "Reads" not in page and "signed in with the owner password" in page
    AuditLog(str(tmp_path), file="reads.jsonl").record("read.mail", actor="Claude", summary="Listed mail folders")
    app, *_ = web()
    server._audit_call("mail_list_folders", {}, True, "[]")
    async with client(app) as c:
        await signed_in(c)
        page = (await c.get("/dashboard/activity?filter=reads")).text
        assert page.count("listed mail folders") == 1 and "Reads are no longer recorded" in page
