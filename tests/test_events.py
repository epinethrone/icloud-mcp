"""MCP events: approval.decided, from the owner's click to a client's poll. Everything here is made up."""
import json
import os
import re
import time
from datetime import datetime

import pytest

from icloud_mcp import events as E
from icloud_mcp.bridge import BridgeError, MacBridge
from icloud_mcp.cal import CalendarService
from icloud_mcp.mail import DraftGone, MailService, SendUnknown

import test_dashboard as D
import test_oauth_flow as T
from test_dashboard import web  # noqa: F401  (a fixture)
from test_oauth_logging import sign_in
from test_outbox import buttons

NOW = "2026-07-28"


async def rpc(c, token, method, params=None, name=None, version=NOW):
    meta = {"io.modelcontextprotocol/protocolVersion": version, "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"}}
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": version, "Mcp-Method": method,
               **({"Authorization": f"Bearer {token}"} if token else {}), **({"Mcp-Name": name} if name else {})}
    r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {**(params or {}), "_meta": meta}}, headers=headers)
    if r.status_code == 401:
        return r.status_code, {}
    text = r.text if r.headers["content-type"].startswith("application/json") else \
        [x[5:] for x in r.text.splitlines() if x.startswith("data:") and x[5:].strip()][-1]
    return r.status_code, json.loads(text)


async def act(c, token, mcp, qid, action, kind="mail"):
    q = next(x for x in mcp._icloud_dashboard.sources[kind].pending() if x.id == qid)
    return await c.post("/dashboard/approvals/act", headers={**D.SAME, "accept": "application/json"},
                        data={"csrf": token, "kind": kind, "id": qid, "sha": q.sha256, "action": action})


def discard_all(page):
    form = re.search(r'<form[^>]*>(?:(?!</form>).)*discard_all.*?</form>', page, re.S)[0]
    return dict(re.findall(r'name="([a-z]+)" value="([^"]*)"', form))


def names(got):
    return [e["data"]["outbox_id"] for e in got["events"]]


def decisions(mcp, cursor="none"):
    return [tuple(e["data"].values()) for e in mcp._icloud_events.poll(cursor)["events"]]


async def test_a_client_polls_what_the_owner_decided(web):  # noqa: F811
    app, mcp, _, sent = web()
    async with T.client_for(app) as c:
        _, access, _ = await sign_in(c)
        _, got = await rpc(c, access, "server/discover")
        assert got["result"]["capabilities"]["extensions"][E.EXTENSION] == {}
        _, got = await rpc(c, access, "events/list")
        assert [(t["name"], t["delivery"]) for t in got["result"]["events"]] == [(E.NAME, ["poll"])]
        _, got = await rpc(c, access, "events/poll", {"name": E.NAME, "cursor": None}, E.NAME)
        start = got["result"]
        assert start["events"] == [] and not start["truncated"] and not start["hasMore"]

        token = await D.signed_in(c)
        yes, no = D.queue(mcp, "Lunch on Friday", "At noon?"), D.queue(mcp, "Dinner", "At eight?")
        assert (await act(c, token, mcp, yes, "approve")).status_code == 200 and len(sent) == 1
        assert (await act(c, token, mcp, no, "discard")).status_code == 200
        _, got = await rpc(c, access, "events/poll", {"name": E.NAME, "cursor": start["cursor"]}, E.NAME)
        assert [e["data"] for e in got["result"]["events"]] == [{"outbox_id": yes, "kind": "mail", "decision": "approved"},
                                                                {"outbox_id": no, "kind": "mail", "decision": "discarded"}]
        everything = json.dumps(got) + mcp._icloud_events.path.read_text()
        assert not any(x in everything for x in ("Lunch", "Dinner", "noon", "example.org", "bob"))
        _, got = await rpc(c, access, "events/poll", {"name": E.NAME, "cursor": got["result"]["cursor"]}, E.NAME)
        assert got["result"]["events"] == []


async def test_what_a_poll_refuses(web):  # noqa: F811
    app, mcp, *_ = web()
    async with T.client_for(app) as c:
        _, access, _ = await sign_in(c)
        for params, name, code in (({"name": E.NAME}, None, -32020), ({"name": E.NAME}, "other", -32020), ({"name": "other"}, "other", -32023),
                                   ({"name": E.NAME, "arguments": {"to": "x"}}, E.NAME, -32602), ({"name": E.NAME, "maxEvents": 0}, E.NAME, -32602),
                                   ({"name": E.NAME, "maxAgeMs": -1}, E.NAME, -32602), ({"name": E.NAME, "maxAgeMs": 10**30}, E.NAME, -32602)):
            status, got = await rpc(c, access, "events/poll", params, name)
            assert got["error"]["code"] == code, params
            assert code != -32020 or status == 400
        assert (await rpc(c, None, "events/poll", {"name": E.NAME}, E.NAME))[0] == 401
        for method in ("events/list", "events/poll"):                           # not there for older protocol revisions
            old = await c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {"name": E.NAME}},
                               headers={"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {access}",
                                        "MCP-Protocol-Version": "2025-06-18"})
            assert "-32601" in old.text, method
        assert (await rpc(c, access, "events/list", {"cursor": "x"}))[1]["error"]["code"] == -32602


def everything(web, **extra):  # noqa: F811
    """A server with every queue, and one request waiting in each: {kind: outbox_id}. Invitations wait only with the dashboard."""
    app, mcp, _, sent = web(ALLOW_CALENDAR_INVITES="approve", ENABLE_IMESSAGE="true", IMESSAGE_ALLOW_SEND="true",
                            IMESSAGE_SEND_ALLOWLIST="anna@example.org", BRIDGE_TOKEN="t" * 40, **extra)
    boxes = mcp._icloud_outboxes
    text = json.dumps({"handle": "anna@example.org", "to": {"participants": [{"handle": "anna@example.org"}]}, "text": "Running late"})
    ids = {"mail": boxes["mail"].add(b"From: me@icloud.com\r\nTo: bob@example.org\r\nSubject: Hi\r\n\r\nHi", ["bob@example.org"]).id,
           "imessage": boxes["imessage"].add(text.encode(), ["anna@example.org"]).id}
    if boxes["calendar"] is not None:
        ids["calendar"] = boxes["calendar"].add(b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n", ["jana@example.org"],
                                                {"op": "create", "summary": "Autumn fair", "start": "2026-10-22T18:00:00+02:00"}).id
    return app, mcp, ids


def the_mac(monkeypatch, fails=None):
    def call(self, op, args=None):
        if op == "imessage_send" and fails:
            raise BridgeError(fails)
        if op == "imessage_send":
            return {"status": "sent"}
        return {"chat": {"chat_id": "anna@example.org", "participants": ["anna@example.org"], "services": ["iMessage"]}, "messages": [],
                "complete": True}
    monkeypatch.setattr(MacBridge, "call", call)


@pytest.mark.parametrize("kind", ["mail", "calendar", "imessage"])
@pytest.mark.parametrize("action, decision", [("approve", "approved"), ("discard", "discarded")])
async def test_every_kind_is_reported_from_the_dashboard(web, monkeypatch, kind, action, decision):  # noqa: F811
    app, mcp, ids = everything(web)
    the_mac(monkeypatch)
    monkeypatch.setattr(CalendarService, "release", lambda self, q: "Added.")
    async with D.client(app) as c:
        r = await act(c, await D.signed_in(c), mcp, ids[kind], action, kind)
        assert r.status_code == 200, r.text
    assert decisions(mcp) == [(ids[kind], kind, decision)]
    assert not any(x in mcp._icloud_events.path.read_text() for x in ("anna", "jana", "Autumn", "Running"))


@pytest.mark.parametrize("action, decision", [("approve", "approved"), ("discard", "discarded")])
async def test_an_imessage_is_reported_from_the_older_page(web, monkeypatch, action, decision):  # noqa: F811
    app, mcp, ids = everything(web, DASHBOARD="false")
    the_mac(monkeypatch)
    async with D.client(app) as c:
        page = (await c.post("/outbox", data={"password": D.PASSWORD})).text
        await c.post("/outbox/act", data=buttons(page[page.index(ids["imessage"]) - 200:], action))
    assert decisions(mcp) == [(ids["imessage"], "imessage", decision)]


@pytest.mark.parametrize("dashboard", ["true", "false"])
@pytest.mark.parametrize("error, reported", [("the Mac did not pick up the request", False), ("Messages did not answer in time", True)])
async def test_a_failed_imessage_is_reported_only_when_it_is_no_longer_queued(web, monkeypatch, dashboard, error, reported):  # noqa: F811
    app, mcp, ids = everything(web, DASHBOARD=dashboard)
    the_mac(monkeypatch, fails=error)
    async with D.client(app) as c:
        if dashboard == "true":
            assert (await act(c, await D.signed_in(c), mcp, ids["imessage"], "approve", "imessage")).status_code == 502
        else:
            page = (await c.post("/outbox", data={"password": D.PASSWORD})).text
            await c.post("/outbox/act", data=buttons(page[page.index(ids["imessage"]) - 200:], "approve"))
    assert decisions(mcp) == ([(ids["imessage"], "imessage", "approved")] if reported else [])
    assert bool(mcp._icloud_outboxes["imessage"].pending()) is not reported


@pytest.mark.parametrize("kind, dashboard", [("mail", "true"), ("calendar", "true"), ("mail", "false")])
async def test_a_failed_mail_or_invitation_is_no_event_even_when_it_expires_meanwhile(web, monkeypatch, kind, dashboard):  # noqa: F811
    app, mcp, ids = everything(web, DASHBOARD=dashboard)
    waiting = mcp._icloud_outboxes[kind].pending()

    def fail(self, *a, **kw):
        waiting[0].expires_at = 0
        raise RuntimeError("refused")
    monkeypatch.setattr(CalendarService, "release", fail)
    monkeypatch.setattr(MailService, "_send_and_file", fail)
    async with D.client(app) as c:
        if dashboard == "true":
            assert (await act(c, await D.signed_in(c), mcp, ids[kind], "approve", kind)).status_code == 502
        else:
            page = (await c.post("/outbox", data={"password": D.PASSWORD})).text
            await c.post("/outbox/act", data=buttons(page, "approve"))
    assert waiting[0].expires_at == 0 and decisions(mcp) == []


@pytest.mark.parametrize("error", [SendUnknown, DraftGone])
async def test_a_mail_that_left_the_queue_without_a_clear_answer_is_reported_approved(web, monkeypatch, error):  # noqa: F811
    app, mcp, ids = everything(web)                                            # approved, and no longer waiting: the agent must hear

    def fail(self, item_id, *, warned=False):
        self.outbox.claim(item_id)
        raise error("no clear answer")
    monkeypatch.setattr(MailService, "release", fail)
    async with D.client(app) as c:
        assert (await act(c, await D.signed_in(c), mcp, ids["mail"], "approve")).status_code == 502
    assert decisions(mcp) == [(ids["mail"], "mail", "approved")]


async def test_the_older_outbox_page_reports_too(web):  # noqa: F811
    app, mcp, *_ = web(DASHBOARD="false")
    box = mcp._icloud_outboxes["mail"]
    async with D.client(app) as c:
        ids = [box.add(f"From: me@icloud.com\r\nTo: bob@example.org\r\nSubject: {n}\r\n\r\nHi".encode(), ["bob@example.org"]).id for n in range(4)]
        for qid, action in ((ids[0], "approve"), (ids[1], "discard")):
            page = (await c.post("/outbox", data={"password": D.PASSWORD})).text
            form = buttons(page, action)
            assert form["id"] in ids
            await c.post("/outbox/act", data=form)
        page = (await c.post("/outbox", data={"password": D.PASSWORD})).text
        await c.post("/outbox/act", data=discard_all(page))
    got = decisions(mcp)
    assert box.pending() == [] and sorted(x[0] for x in got) == sorted(ids)
    assert [x[2] for x in got] == ["approved", "discarded", "discarded", "discarded"]


async def test_of_two_open_tabs_only_the_first_is_reported(web, monkeypatch):  # noqa: F811
    app, mcp, *_ = web()
    src = mcp._icloud_dashboard.sources["mail"]
    async with D.client(app) as c:
        token = await D.signed_in(c)
        qid = D.queue(mcp)
        real = src.describe

        def slow(q, context=None):                                              # meanwhile the other tab decides
            v = real(q, context)
            src.mail.outbox.claim(q.id)
            return v
        monkeypatch.setattr(src, "describe", slow)
        assert (await act(c, token, mcp, qid, "approve")).status_code == 502
        qid = D.queue(mcp, "Another")
        await act(c, token, mcp, qid, "discard")
    assert decisions(mcp) == []


async def test_on_the_older_page_a_discard_that_came_too_late_is_not_reported(web, monkeypatch):  # noqa: F811
    app, mcp, ids = everything(web, DASHBOARD="false")
    box = mcp._icloud_outboxes["mail"]
    box.add(b"From: me@icloud.com\r\nTo: bob@example.org\r\nSubject: Two\r\n\r\nHi", ["bob@example.org"])
    monkeypatch.setattr(box, "claim", lambda i: None)                           # the other tab took it a moment ago
    async with D.client(app) as c:
        page = (await c.post("/outbox", data={"password": D.PASSWORD})).text
        assert "Discarded." in (await c.post("/outbox/act", data=buttons(page, "discard"))).text
        await c.post("/outbox/act", data=discard_all(page))
    assert decisions(mcp) == []


async def test_the_whole_answer_as_a_client_gets_it(web):  # noqa: F811
    app, mcp, *_ = web()
    log = mcp._icloud_events
    async with T.client_for(app) as c:
        _, access, _ = await sign_in(c)

        async def poll(**params):
            return (await rpc(c, access, "events/poll", {"name": E.NAME, **params}, E.NAME))[1]["result"]
        start = (await poll())["cursor"]
        for n in range(E.PAGE + 2):
            log.record(f"q{n}", "mail", "approved")
        got = await poll(cursor=start, maxEvents=2)
        first, second = got.pop("events")
        got.pop("_meta", None)                                                  # the SDK's own
        assert got == {"resultType": "complete", "cursor": got["cursor"], "truncated": False, "hasMore": True, "nextPollMs": 30_000}
        assert set(first) == {"eventId", "name", "timestamp", "data"} and first["name"] == E.NAME
        assert first["eventId"].startswith("evt_") and first["eventId"] != second["eventId"]
        at = datetime.fromisoformat(first["timestamp"])
        assert first["timestamp"].endswith("Z") and abs(at.timestamp() - time.time()) < 60
        rest = await poll(cursor=got["cursor"])
        assert [e["data"]["outbox_id"] for e in rest["events"]] == [f"q{n}" for n in range(2, E.PAGE + 2)] and not rest["hasMore"]
        assert len((await poll(cursor=start, maxEvents=1000))["events"]) == E.PAGE
        log._items[0]["at"] -= 600
        late = await poll(cursor=start, maxAgeMs=60_000, maxEvents=1)
        assert late["truncated"] and late["events"][0]["data"]["outbox_id"] == "q1"
        listed = (await rpc(c, access, "events/list"))[1]["result"]
        listed.pop("_meta", None)
        assert listed == {"resultType": "complete", "events": [E.EVENT_TYPE]}


async def test_nothing_is_given_or_lost_while_the_owner_has_paused(web):  # noqa: F811
    app, mcp, *_ = web()
    log = mcp._icloud_events
    start = log.poll()["cursor"]
    log.record("q0", "mail", "approved")
    paused = log.path.parent / "paused"
    paused.touch()
    async with T.client_for(app) as c:
        _, access, _ = await sign_in(c)
        got = (await rpc(c, access, "events/poll", {"name": E.NAME, "cursor": start}, E.NAME))[1]["result"]
        assert got["events"] == [] and got["cursor"] == start and not got["truncated"]
        paused.unlink()
        got = (await rpc(c, access, "events/poll", {"name": E.NAME, "cursor": got["cursor"]}, E.NAME))[1]["result"]
        assert [e["data"]["outbox_id"] for e in got["events"]] == ["q0"]


def test_cursors_survive_a_restart_and_a_gap_is_said(tmp_path, monkeypatch):
    log = E.ApprovalEvents(str(tmp_path))
    start = log.poll()["cursor"]
    log = E.ApprovalEvents(str(tmp_path))                                       # a restart before the first decision
    for n in range(3):
        log.record(f"q{n}", "calendar", "approved")
    first = log.poll(start, max_events=2)
    assert names(first) == ["q0", "q1"] and first["hasMore"] and not first["truncated"]
    log = E.ApprovalEvents(str(tmp_path))
    assert log.poll(start, max_events=2) == first and names(log.poll(first["cursor"])) == ["q2"]
    assert os.stat(log.path).st_mode & 0o077 == 0
    epoch = start.split("-")[0]
    for bad in ("", "x", "2", "-2", f"{epoch}-9", f"{epoch}-", f"{epoch}-x", f"{epoch}-{'9' * 40}", f"{epoch}-٣", "other-2"):
        got = log.poll(bad)                                                     # not ours: what is kept, and that there may be a gap
        assert got["truncated"] and names(got) == ["q0", "q1", "q2"] and got["cursor"] == f"{epoch}-3", bad
    monkeypatch.setattr(E, "KEEP", 2)
    log.record("q3", "mail", "discarded")
    got = log.poll(start)
    assert got["truncated"] and names(got) == ["q2", "q3"]


def test_after_failed_writes_and_a_restart_an_old_cursor_says_there_is_a_gap(tmp_path, monkeypatch):
    log = E.ApprovalEvents(str(tmp_path))
    log.record("q0", "mail", "approved")
    with monkeypatch.context() as m:
        m.setattr(E.os, "replace", lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        log.record("q1", "mail", "approved")
        cursor = log.poll()["cursor"]
    log = E.ApprovalEvents(str(tmp_path))                                       # the file ends at q0, so the numbers come again
    log.record("q2", "mail", "approved")
    got = log.poll(cursor)
    assert got["truncated"] and "q2" in names(got)
    assert not list(tmp_path.glob(".events-*"))


@pytest.mark.parametrize("content", ["{broken", "[]", '{"seq": 1, "items": []}',
                                     '{"epoch": "e", "seq": 1, "items": [{"seq": 1, "at": "x", "id": "i", "data": {}}]}',
                                     '{"epoch": "e", "seq": 1, "items": [{"seq": "1", "at": 1, "id": "i", "data": {}}]}'])
def test_a_damaged_file_costs_the_history_and_says_so(tmp_path, content):
    (tmp_path / "events.json").write_text(content)
    log = E.ApprovalEvents(str(tmp_path))
    log.record("q0", "mail", "approved")
    got = log.poll("e-1")
    assert got["truncated"] and names(got) == ["q0"]


def test_a_file_that_holds_more_than_record_writes_is_damaged(tmp_path):
    good = {"seq": 1, "at": 1_700_000_000, "id": "evt_x", "data": {"outbox_id": "q0", "kind": "mail", "decision": "approved"}}
    (tmp_path / "events.json").write_text(json.dumps({"epoch": "e", "seq": 1, "items": [good]}))
    got = E.ApprovalEvents(str(tmp_path)).poll("e-0")                           # what record() writes still loads
    assert names(got) == ["q0"] and not got["truncated"]
    data = good["data"]
    items = [{**good, "data": {**data, "subject": "Lunch"}}, {**good, "data": {"outbox_id": "q0", "kind": "mail"}},
             {**good, "data": {**data, "kind": "sms"}}, {**good, "data": {**data, "decision": "maybe"}},
             {**good, "data": {**data, "outbox_id": 7}}, {**good, "at": float("nan")}, {**good, "at": float("inf")},
             {**good, "at": 10**20}, {**good, "at": -1}, {**good, "seq": 0}, {**good, "note": "x"}]
    files = [{"epoch": "e", "seq": 1, "items": [item]} for item in items]
    files += [{"epoch": "e", "seq": E.KEEP + 1, "items": [{**good, "seq": n + 1} for n in range(E.KEEP + 1)]},
              {"epoch": "e", "seq": 2, "items": [{**good, "seq": 2}, good]},     # not in order
              {"epoch": "e", "seq": 1, "items": [good, good]},                    # the same number twice
              {"epoch": "e", "seq": 0, "items": [good]},                          # past the head
              {"epoch": "e", "seq": -1, "items": []}, {"epoch": "e-1", "seq": 1, "items": [good]}]
    for content in files:
        (tmp_path / "events.json").write_text(json.dumps(content))
        log = E.ApprovalEvents(str(tmp_path))
        got = log.poll("e-0")                                                   # damaged: a new epoch, nothing served, a gap said
        assert got["truncated"] and got["events"] == [] and not got["cursor"].startswith("e-"), content
        log.record("q1", "mail", "discarded")                                   # and it goes on working
        assert names(log.poll(got["cursor"])) == ["q1"]


def test_a_cursor_that_is_not_ours_stays_as_it_is_during_a_pause(tmp_path):
    log = E.ApprovalEvents(str(tmp_path), paused=lambda: True)
    assert log.poll("")["cursor"] == "" and log.poll("x")["cursor"] == "x"


def test_a_folder_that_cannot_be_written_stops_nothing(tmp_path):
    (tmp_path / "file").write_text("")
    log = E.ApprovalEvents(str(tmp_path / "file"))
    start = log.poll()["cursor"]
    log.record("q0", "mail", "approved")
    assert names(log.poll(start)) == ["q0"]


def test_a_server_without_an_approval_queue_offers_no_events(web):  # noqa: F811
    assert E.EXTENSION in web()[1]._lowlevel_server.extensions
    only_invitations = web(ENABLE_MAIL="false", ALLOW_CALENDAR_INVITES="approve")[1]
    assert only_invitations._icloud_outboxes["mail"] is None and E.EXTENSION in only_invitations._lowlevel_server.extensions
    mcp = web(READ_ONLY="true")[1]
    assert not any(mcp._icloud_outboxes.values()) and E.EXTENSION not in mcp._lowlevel_server.extensions
