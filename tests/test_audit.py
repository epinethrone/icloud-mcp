"""The activity log: append-only lines in a hash chain, pruned by age, never holding bodies or secrets."""
import json
import os
import threading
import time

import pytest

from icloud_mcp import audit, server
from icloud_mcp.audit import AuditLog


def test_entries_chain_and_verify(tmp_path):
    a = AuditLog(str(tmp_path))
    a.record("signin.password", actor="owner", via="password", summary="Signed in with the owner password")
    a.record("tool.mail", actor="Claude", summary="Moved messages (3) to Archive", count=3, destination="Archive")
    assert oct(os.stat(tmp_path / "audit.jsonl").st_mode & 0o777) == "0o600"
    newest = a.entries()
    assert [e["action"] for e in newest] == ["tool.mail", "signin.password"]
    assert newest[0]["details"] == {"count": 3, "destination": "Archive"}
    assert a.verify() == {"ok": True, "entries": 2, "since": newest[1]["t"]}
    # a new process continues the same chain
    AuditLog(str(tmp_path)).record("server.paused", actor="owner", summary="Paused all tools")
    assert AuditLog(str(tmp_path)).verify()["ok"] is True


def test_a_changed_or_removed_line_breaks_the_chain(tmp_path):
    a = AuditLog(str(tmp_path))
    for i in range(4):
        a.record("tool.mail", actor="Claude", summary=f"Moved messages ({i})")
    path = tmp_path / "audit.jsonl"
    lines = path.read_text().splitlines()
    changed = json.loads(lines[1])
    changed["summary"] = "Nothing happened"
    path.write_text("\n".join([lines[0], json.dumps(changed), *lines[2:]]) + "\n")
    assert a.verify() == {"ok": False, "entries": 4, "broken_at": 2, "since": json.loads(lines[0])["t"]}
    path.write_text("\n".join([lines[0], *lines[2:]]) + "\n")           # a removed line
    assert a.verify()["ok"] is False


def test_only_new_entries_are_walked_again(tmp_path, monkeypatch):
    a = AuditLog(str(tmp_path))
    for i in range(4):
        a.record("tool.mail", actor="Claude", summary=str(i))
    first = a.verify()
    a.record("tool.mail", actor="Claude", summary="4")
    walked, digest = [], audit._digest
    monkeypatch.setattr(audit, "_digest", lambda prev, e: walked.append(e["summary"]) or digest(prev, e))
    assert a.verify() == a.verify() == {**first, "entries": 5} and walked == ["4"]


@pytest.mark.parametrize("change", [
    lambda lines: [lines[0], lines[1].replace('"1"', '"x"'), *lines[2:]], lambda lines: [lines[0], *lines[2:]], lambda lines: lines[2:],
    lambda lines: lines[:2], lambda lines: [*lines, lines[-1]], lambda lines: [*lines[:-1], lines[-1][:-9]], lambda lines: [],
], ids=["an entry changed", "one removed", "the oldest pruned", "the newest removed", "one repeated", "the last cut short", "emptied"])
@pytest.mark.parametrize("newline", ["\n", ""], ids=["", "no newline at the end"])
@pytest.mark.parametrize("then", ["nothing", "another entry", "a look and another entry"])
def test_what_changed_after_it_was_walked_is_found_as_by_a_first_look(tmp_path, change, newline, then):
    a, path = AuditLog(str(tmp_path)), tmp_path / "audit.jsonl"
    for i in range(4):
        a.record("tool.mail", actor="Claude", summary=str(i))
    assert a.verify()["entries"] == 4
    lines = change(path.read_text().splitlines())
    path.write_text("\n".join(lines) + (newline if lines else ""))
    if then == "a look and another entry":
        a.verify()
    if then != "nothing":
        a.record("tool.mail", actor="Claude", summary="4")
    assert a.verify() == AuditLog(str(tmp_path)).verify()


@pytest.mark.parametrize("hide", [lambda b: b"\xef\xbb\xbf" + b, lambda b: b.decode().encode("utf-16"), lambda b: b.decode().encode("utf-32"),
                                  lambda b: b.replace(b",", b",\r", 1)], ids=["a byte order mark", "UTF-16", "UTF-32", "a carriage return"])
def test_an_entry_that_is_hidden_from_the_page_is_a_changed_one(tmp_path, hide):
    a, path = AuditLog(str(tmp_path)), tmp_path / "audit.jsonl"
    for i in range(3):
        a.record("tool.mail", actor="Claude", summary=str(i))
    lines = path.read_bytes().splitlines()
    path.write_bytes(b"\n".join([lines[0], hide(lines[1]), lines[2]]) + b"\n")
    assert [e["summary"] for e in a.entries()] == ["2", "0"]
    assert a.verify()["ok"] is False and a.verify()["broken_at"] == 2


def test_a_byte_that_is_no_text_does_not_break_the_page(tmp_path):
    a, path = AuditLog(str(tmp_path)), tmp_path / "audit.jsonl"
    for i in range(3):
        a.record("tool.mail", actor="Claude", summary=str(i))
    path.write_bytes(path.read_bytes().replace(b'"1"', b'"\xff"'))
    assert [e["summary"] for e in a.entries()] == ["2", "\ufffd", "0"] and a.verify()["broken_at"] == 2


def test_an_entry_that_is_being_written_is_not_a_changed_one(tmp_path):
    a = AuditLog(str(tmp_path))
    a.record("tool.mail", actor="Claude", summary="0")
    whole, seen = a.path.read_bytes(), []
    look = threading.Thread(target=lambda: seen.append(a.verify()))
    with a._lock:                                                           # as record() holds it
        a.path.write_bytes(whole + b'{"t":1,"act')
        look.start()
        look.join(0.3)
        a.path.write_bytes(whole)
    look.join(10)
    assert seen[0]["ok"] is True and seen[0]["entries"] == 1


def test_a_line_separator_in_a_text_does_not_look_like_a_changed_line(tmp_path):
    a = AuditLog(str(tmp_path), keep_days=1)
    summary = "Moved item “one\u2028two\u2029three\u0085four”"
    a.record("tool.drive", actor="Claude", summary=summary)
    a.record("tool.mail", actor="Claude", summary="Moved messages (1) to Archive")
    assert a.verify()["ok"] is True and a.verify()["entries"] == 2
    assert [e["summary"] for e in a.entries()] == ["Moved messages (1) to Archive", summary]
    a._prune()
    assert a.verify()["entries"] == 2


def test_old_entries_are_pruned_and_the_rest_still_verifies(tmp_path, monkeypatch):
    a = AuditLog(str(tmp_path), keep_days=1)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() - 3 * 86400)
    a.record("tool.mail", actor="Claude", summary="Old")
    monkeypatch.setattr(time, "time", real)
    a._pruned_at = 0
    a.record("tool.mail", actor="Claude", summary="New")
    assert [e["summary"] for e in a.entries()] == ["New"]
    assert a.verify()["ok"] is True


def test_an_entry_written_while_old_ones_are_dropped_is_kept(tmp_path, monkeypatch):
    a, read = AuditLog(str(tmp_path), keep_days=1), AuditLog._lines
    a.path.write_text(json.dumps({"t": 1, "action": "old"}) + "\n")
    writer = threading.Thread(target=a.record, args=("tool.mail",), kwargs={"actor": "Claude"})

    def meanwhile(self):
        lines = read(self)
        writer.start()
        writer.join(0.3)
        return lines
    monkeypatch.setattr(AuditLog, "_lines", meanwhile)
    a.prune_hourly()
    monkeypatch.setattr(AuditLog, "_lines", read)
    writer.join()
    assert [e["action"] for e in a.entries()] == ["tool.mail"]


def test_writing_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    a = AuditLog(str(blocker / "sub"))           # a data dir that cannot exist
    a.record("tool.mail", actor="Claude", summary="Moved")
    assert a.entries() == []


def test_disabled_log_records_nothing(tmp_path):
    a = AuditLog(str(tmp_path), enabled=False)
    a.record("tool.mail", actor="Claude", summary="Moved")
    assert not (tmp_path / "audit.jsonl").exists()


def test_tool_lines_name_the_target_but_never_the_body(tmp_path, monkeypatch):
    a = AuditLog(str(tmp_path))
    monkeypatch.setattr(server, "_audit", a)
    monkeypatch.setattr(server, "_WRITE_TOOLS", {"mail_send_message", "mail_move_messages"})
    server._audit_call("mail_send_message", {"to": ["bob@example.org"], "subject": "Lunch", "body": "secret plans",
                                             "attachments": [{"content_base64": "AAAA"}]}, True,
                       '{"status":"queued_for_owner_approval","sent":false}')
    server._audit_call("mail_move_messages", {"folder": "INBOX", "uids": [1, 2, 3], "destination": "Archive"}, True, "{}")
    server._audit_call("mail_get_message", {"folder": "INBOX", "uid": 1}, True, "{}")          # reads are not recorded
    raw = (tmp_path / "audit.jsonl").read_text()
    assert "secret plans" not in raw and "AAAA" not in raw
    moved, sent = a.entries()
    assert sent["action"] == "tool.queued" and sent["summary"] == "Asked to send message “Lunch” (waiting for your approval)"
    assert sent["details"]["to"] == ["bob@example.org"] and sent["actor"] == "Local client"
    assert moved["summary"] == "Moved messages (3) to Archive" and moved["details"]["count"] == 3


def test_a_tool_with_an_action_parameter_is_logged_without_breaking_the_call(tmp_path, monkeypatch):
    """protects: a write tool whose parameter is called `action` (mail_run_bulk_action) gets its activity line, and the call
    that already did its work does not end in an error. fails_when: the parameter collides with AuditLog.record's own `action`.
    no_claim: the wording of the line; only that it is written with the tool's action kept."""
    from icloud_mcp import server as S
    from icloud_mcp.audit import AuditLog
    monkeypatch.setattr(S, "_audit", AuditLog(str(tmp_path)))
    monkeypatch.setattr(S, "_WRITE_TOOLS", {"mail_run_bulk_action"})
    S._audit_call("mail_run_bulk_action", {"action": "archive", "folder": "INBOX"}, True, '{"status": "done"}')
    (e,) = S._audit.entries(5)
    assert e["action"] == "tool.mail" and e["details"]["tool_action"] == "archive" and e["details"]["folder"] == "INBOX"
