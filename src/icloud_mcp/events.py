"""MCP events: a client can hear that the owner approved or discarded something an agent queued.

This is the Events extension, SEP-3415 (`io.modelcontextprotocol/events`, beta, protocol revision 2026-07-28 and later):
https://github.com/modelcontextprotocol/experimental-ext-triggers-events/blob/main/specification/beta/events/events.mdx. No release
of the Python SDK has it yet (python-sdk #3822 is open), so its two methods for polling are served here.

One event type, `approval.decided`. An event names the queued request by its outbox_id and says approved or discarded: never a text,
subject, title, name or address. The last KEEP decisions are kept in DATA_DIR/events.json (mode 600), so a client's cursor survives
a restart. A cursor is '<epoch>-<number>'. The epoch changes whenever the file could not be read or written, because the numbers may
start again after that. Decisions that a full disk never let through and a restart then dropped cannot be told to a client that did
not poll in between.
"""
from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Callable

from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import MCP_NAME_HEADER, decode_header_value
from mcp_types import HEADER_MISMATCH, INVALID_PARAMS, METHOD_NOT_FOUND, PaginatedRequestParams, RequestParams
from pydantic import Field, StrictInt

log = logging.getLogger(__name__)

EXTENSION = "io.modelcontextprotocol/events"
SINCE = "2026-07-28"                           # the first protocol revision with extensions; revisions are dates, so they compare
NOT_FOUND = -32023                             # SEP-3415, "Error Handling"
NAME = "approval.decided"
KEEP = 200                                     # decisions kept for clients that were away
PAGE = 50                                      # events in one answer at most
NEXT_POLL_MS = 30_000
EVENT_TYPE: dict[str, Any] = {
    "name": NAME,
    "description": "The owner approved or discarded a request an agent had queued. Approved means the owner released it, not that it "
                   "arrived. Never queue the request again because of this event. A request that expires unanswered is not reported.",
    "delivery": ["poll"],
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "payloadSchema": {
        "type": "object", "required": ["outbox_id", "kind", "decision"],
        "properties": {"outbox_id": {"type": "string", "description": "What the tool returned when it queued the request."},
                       "kind": {"type": "string", "description": "mail, imessage or calendar."},
                       "decision": {"type": "string", "enum": ["approved", "discarded"]}},
    },
}


class PollParams(RequestParams):
    name: str
    arguments: dict[str, Any] | None = None
    cursor: str | None = None
    max_age_ms: Annotated[StrictInt, Field(ge=0, le=31_536_000_000)] | None = None   # at most a year; more is a bad request, not a crash
    max_events: Annotated[StrictInt, Field(ge=1)] | None = None


def _is_item(x: Any) -> bool:
    """Exactly what record() writes, nothing more: a poll serves data as stored, so a file holding anything else (a hand
    edit, corruption, a newer version's file after a downgrade) is damaged, never served."""
    if not isinstance(x, dict) or set(x) != {"seq", "at", "id", "data"}:
        return False
    data = x["data"]
    return (type(x["seq"]) is int and 1 <= x["seq"] < 2**63
            and type(x["at"]) in (int, float) and math.isfinite(x["at"]) and 0 <= x["at"] < 4_102_444_800   # before 2100
            and isinstance(x["id"], str) and 0 < len(x["id"]) <= 64
            and isinstance(data, dict) and set(data) == {"outbox_id", "kind", "decision"}
            and isinstance(data["outbox_id"], str) and 0 < len(data["outbox_id"]) <= 64
            and data["kind"] in ("mail", "imessage", "calendar") and data["decision"] in ("approved", "discarded"))


def _is_file(data: Any) -> bool:
    if not isinstance(data, dict) or set(data) != {"epoch", "seq", "items"}:
        return False
    epoch, head, items = data["epoch"], data["seq"], data["items"]
    seqs = [x["seq"] for x in items] if isinstance(items, list) and all(map(_is_item, items)) else None
    return (isinstance(epoch, str) and 0 < len(epoch) <= 64 and "-" not in epoch
            and type(head) is int and 0 <= head < 2**63
            and seqs is not None and len(items) <= KEEP
            and seqs == sorted(set(seqs)) and (not seqs or seqs[-1] <= head))


class ApprovalEvents:
    """One process writes, like the outbox. While `paused` a poll gives nothing new, and the client's cursor stays where it is."""

    def __init__(self, data_dir: str, paused: Callable[[], bool] = lambda: False):
        self.path, self.paused = Path(data_dir) / "events.json", paused
        self._lock = threading.Lock()
        self._epoch, self._seq, self._items = os.urandom(6).hex(), 0, []     # _seq numbers the newest; the last KEEP, oldest first
        try:
            data = json.loads(self.path.read_text())
            if not _is_file(data):
                raise ValueError
            self._epoch, self._seq, self._items = data["epoch"], data["seq"], data["items"]
            return
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("The events file could not be read (%s); starting with none", type(e).__name__)
        try:
            self._save()                       # so a cursor given before the first decision is still known after a restart
        except OSError as e:
            log.warning("The events file could not be written: %s", type(e).__name__)

    def record(self, outbox_id: str, kind: str, decision: str) -> None:
        """Called by the approval pages after the decision was carried out. Never raises: the decision stands either way."""
        try:
            with self._lock:
                self._seq += 1
                self._items = [*self._items, {"seq": self._seq, "at": time.time(), "id": f"evt_{os.urandom(12).hex()}",
                                              "data": {"outbox_id": outbox_id, "kind": kind, "decision": decision}}][-KEEP:]
                try:
                    self._save()
                except OSError:
                    self._epoch = os.urandom(6).hex()      # a restart would go on from the older file, with these numbers again
                    raise
        except OSError as e:
            log.warning("The events file could not be written: %s", type(e).__name__)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".events-", suffix=".tmp")     # mkstemp makes it mode 600
        try:
            with os.fdopen(fd, "w") as f:
                json.dump({"epoch": self._epoch, "seq": self._seq, "items": self._items}, f)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def poll(self, cursor: str | None = None, max_age_ms: int | None = None, max_events: int | None = None) -> dict[str, Any]:
        """The decisions after cursor, oldest first. No cursor starts from now. truncated says that some can no longer be given."""
        with self._lock:
            epoch, head, items = self._epoch, self._seq, self._items
        if self.paused():
            return self._page(f"{epoch}-{head}" if cursor is None else cursor, False, False, [])
        truncated = False
        if cursor is None:
            after = head
        else:
            mine, _, number = cursor.partition("-")
            known = mine == epoch and len(number) < 19 and number.isascii() and number.isdigit() and int(number) <= head
            after, truncated = (int(number), False) if known else (0, True)      # not ours, or from before a gap: all that is kept
        new = [x for x in items if x["seq"] > after]
        truncated |= len(new) < head - after
        if max_age_ms is not None:
            young = [x for x in new if x["at"] >= time.time() - max_age_ms / 1000]
            new, truncated = young, truncated or len(young) < len(new)
        page = new[:min(max_events or PAGE, PAGE)]
        more = len(new) > len(page)
        return self._page(f"{epoch}-{page[-1]['seq'] if more else head}", truncated, more, page)

    @staticmethod
    def _page(cursor: str, truncated: bool, more: bool, page: list[dict[str, Any]]) -> dict[str, Any]:
        return {"resultType": "complete", "cursor": cursor, "truncated": truncated, "hasMore": more, "nextPollMs": NEXT_POLL_MS,
                "events": [{"eventId": x["id"], "name": NAME, "data": x["data"], "timestamp":
                            datetime.fromtimestamp(x["at"], timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")}
                           for x in page]}

    # -- the methods -----------------------------------------------------------------------------------------------------------
    def attach(self, server: Any) -> None:
        """Serve the methods on the SDK's low-level server and say so in its capabilities."""
        server.add_request_handler("events/list", PaginatedRequestParams, self._on_list)
        server.add_request_handler("events/poll", PollParams, self._on_poll)
        server.extensions[EXTENSION] = {}

    @staticmethod
    def _gate(ctx: Any) -> None:
        if ctx.protocol_version < SINCE:
            raise MCPError(METHOD_NOT_FOUND, "Method not found", ctx.method)

    async def _on_list(self, ctx: Any, params: PaginatedRequestParams) -> dict[str, Any]:
        self._gate(ctx)
        if params.cursor is not None:
            raise MCPError(INVALID_PARAMS, "There is one page of event types, so no cursor is valid.")
        return {"resultType": "complete", "events": [EVENT_TYPE]}

    async def _on_poll(self, ctx: Any, params: PollParams) -> dict[str, Any]:
        self._gate(ctx)
        if ctx.request is not None and decode_header_value(ctx.request.headers.get(MCP_NAME_HEADER)) != params.name:
            raise MCPError(HEADER_MISMATCH, "The Mcp-Name header must repeat the event's name.")
        if params.name != NAME:
            raise MCPError(NOT_FOUND, "No such event type. events/list names those there are.", {"kind": "event"})
        if params.arguments:
            raise MCPError(INVALID_PARAMS, f"{NAME} takes no arguments.")
        return self.poll(params.cursor, params.max_age_ms, params.max_events)
