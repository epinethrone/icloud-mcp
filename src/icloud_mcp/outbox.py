"""Outbox: outgoing messages wait here until the owner releases them on the dashboard (or /outbox without it).

The MCP token cannot tell the owner from an injected instruction, so sending is split in two: an agent can only
*queue* a message; releasing it needs the owner password, typed in a browser. Queued items are stored as the exact
raw message that will be sent, expire on their own, and can be released at most once: a mail send is noted on disk before it
begins, and one whose outcome nobody knows is told to the owner instead of being offered again.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterator

log = logging.getLogger(__name__)
UNCERTAIN_KEEP_SECONDS = 3 * 86400      # how long the owner is told that a message may or may not have gone out


class OutboxGone(Exception):
    """The entry to replace is no longer waiting: the owner approved or discarded it a moment ago."""


class OutboxFull(Exception):
    pass


@dataclass
class QueuedMessage:
    id: str
    created_at: float
    expires_at: float
    raw: bytes
    recipients: list[str]
    followup: dict[str, Any] | None   # e.g. {"folder": "INBOX", "uid": 7, "flag": "\\Answered"} applied after a successful send
    sha256: str
    key: str | None = None            # what the message was made from (e.g. one saved draft), so asking again finds this entry
    draft: dict[str, Any] | None = None   # {"folder", "uid", "uidvalidity"} of the copy saved in Drafts for this entry (DRAFT_WHILE_WAITING)
    sent_mark: dict[str, Any] | None = None   # {"folder", "uidvalidity", "uidnext"} of Sent when this was queued, if it has a draft

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "created_at": self.created_at, "expires_at": self.expires_at,
                "raw": base64.b64encode(self.raw).decode(), "recipients": self.recipients,
                "followup": self.followup, "sha256": self.sha256, **({"key": self.key} if self.key else {}),
                **({"draft": self.draft} if self.draft else {}), **({"sent_mark": self.sent_mark} if self.sent_mark else {})}

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "QueuedMessage":
        raw = base64.b64decode(d["raw"])
        if hashlib.sha256(raw).hexdigest() != d["sha256"]:
            raise ValueError("outbox entry failed its integrity check")
        return cls(d["id"], d["created_at"], d["expires_at"], raw, list(d["recipients"]), d.get("followup"), d["sha256"], d.get("key"), d.get("draft"),
                   d.get("sent_mark"))


class Outbox:
    def __init__(self, data_dir: str, ttl: int, max_items: int, filename: str = "outbox.json"):
        self.path = Path(data_dir) / filename
        self.ttl, self.max_items = ttl, max_items
        self._lock = threading.RLock()
        self._items: dict[str, QueuedMessage] = {}
        self._uncertain: dict[str, dict[str, Any]] = {}     # sends begun and not known to have ended, on disk before anything leaves
        self._sending: dict[str, QueuedMessage] = {}         # those under way in this process: not uncertain yet
        self._load()

    # -- persistence ---------------------------------------------------------
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
            items, notes = data.get("items", []), data.get("uncertain", [])
            if not isinstance(items, list) or not isinstance(notes, list):
                raise ValueError("not a queue")
        except FileNotFoundError:
            return
        except Exception as e:  # noqa: BLE001  -- unreadable state must never turn into a send
            kept = self.path.with_suffix(".damaged")
            log.error("%s could not be read (%s), so nothing is waiting any more. It was kept as %s.", self.path.name, type(e).__name__, kept.name)
            with contextlib.suppress(OSError):
                os.replace(self.path, kept)
            return
        for d in items:
            try:
                q = QueuedMessage.from_json(d)
                if not (isinstance(q.id, str) and isinstance(q.created_at, (int, float)) and isinstance(q.expires_at, (int, float))):
                    raise ValueError("wrong type")
            except Exception:  # noqa: BLE001  -- skip tampered/corrupt entries
                log.error("Skipped a damaged entry in %s", self.path.name)
                continue
            self._items[q.id] = q
        for u in notes:
            with contextlib.suppress(Exception):
                if 0 <= float(u["at"]) <= time.time() + 86400:      # else it is no date, or one that would never pass
                    self._uncertain[str(u["id"])] = {"id": str(u["id"]), "at": float(u["at"]), "title": str(u["title"]), "to": [str(a) for a in u["to"]]}
        self._prune()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".outbox-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump({"items": [q.to_json() for q in self._items.values()],
                           **({"uncertain": list(self._uncertain.values())} if self._uncertain else {})}, f)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
            with contextlib.suppress(OSError):                   # a power cut must not bring back a message that was just sent;
                folder = os.open(self.path.parent, os.O_RDONLY)  # not every file system can do this, and the file is in place already
                try:
                    os.fsync(folder)
                finally:
                    os.close(folder)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _save_later(self) -> None:
        """Save what has already happened. If that fails, the next save has it; until then a restart reads the note that says
        this message may have gone out, which is the safe thing to believe."""
        try:
            self._save()
        except OSError as e:
            log.error("Could not save %s: %s", self.path.name, e)

    @contextlib.contextmanager
    def _change(self) -> Iterator[None]:
        """Change the queue and save it, or, when it cannot be saved, leave it as it was."""
        with self._lock:
            before = dict(self._items), dict(self._uncertain), dict(self._sending)
            try:
                yield
                self._save()
            except BaseException:
                self._items, self._uncertain, self._sending = before
                raise

    def _prune(self) -> None:
        now = time.time()
        self._items = {k: v for k, v in self._items.items() if v.expires_at > now}
        self._uncertain = {k: u for k, u in self._uncertain.items() if u["at"] + UNCERTAIN_KEEP_SECONDS > now}

    # -- operations ------------------------------------------------------------
    def add(self, raw: bytes, recipients: list[str], followup: dict[str, Any] | None = None, key: str | None = None,
            approval_page: str = "the dashboard's Approvals page (/outbox when the dashboard is off)",
            draft: dict[str, Any] | None = None, replaces: str | None = None, sent_mark: dict[str, Any] | None = None) -> QueuedMessage:
        """Queue a message, or return the entry already waiting for the same bytes or the same key. A key names what the message
        was built from (one saved draft), for when rebuilding it gives different bytes (a fresh Date or Message-ID).
        replaces: the id of a waiting entry this one takes the place of, in one step, so there is never a moment with both or
        neither."""
        with self._lock:
            self._prune()
            sha = hashlib.sha256(raw).hexdigest()
            same = next((q for q in self._items.values() if q.sha256 == sha or (key is not None and q.key == key)), None)
            if same is not None:                 # the same message is already waiting: one entry, not two
                return same
            if replaces is None:
                self.check_room(approval_page)
            elif replaces not in self._items:
                raise OutboxGone(replaces)
            now = time.time()
            q = QueuedMessage(secrets.token_urlsafe(12), now, now + self.ttl, raw, recipients, followup, sha, key, draft, sent_mark)
            with self._change():
                self._items.pop(replaces, None)
                self._items[q.id] = q
            return q

    def check_room(self, approval_page: str = "the dashboard's Approvals page (/outbox when the dashboard is off)") -> None:
        with self._lock:
            self._prune()
            if len(self._items) >= self.max_items:
                raise OutboxFull(f"{len(self._items)} messages are already waiting for owner approval (OUTBOX_MAX={self.max_items}). "
                                 "Nothing was queued. Do not retry: tell the owner to review the queue on "
                                 f"{approval_page}, where they can send or discard what is waiting.")

    def unsettled(self) -> list[QueuedMessage]:
        """What waits, and what is being sent at this moment (see is_sending)."""
        with self._lock:
            return [*self.pending(), *self._sending.values()]

    def is_sending(self, item_id: str) -> bool:
        with self._lock:
            return item_id in self._sending

    def pending(self) -> list[QueuedMessage]:
        with self._lock:
            self._prune()
            return sorted(self._items.values(), key=lambda q: q.created_at)

    def claim(self, item_id: str) -> QueuedMessage | None:
        """Atomically remove and return an item, so it can be released at most once."""
        with self._lock:
            self._prune()
            q = self._items.get(item_id)
            if q:
                with self._change():
                    del self._items[item_id]
            return q

    def replace(self, item_id: str, sha256: str, raw: bytes) -> QueuedMessage | None:
        """Swap a waiting item's message for a new version of it (a file the owner or an upload added). Only when the item is
        still the version the caller read, so two uploads at once cannot both win; the new bytes get their own hash, which
        the approval page then shows and checks."""
        with self._lock:
            self._prune()
            q = self._items.get(item_id)
            if q is None or q.sha256 != sha256:
                return None
            q = replace(q, raw=raw, sha256=hashlib.sha256(raw).hexdigest())
            self._items[item_id] = q
            self._save()
            return q

    def begin_send(self, item_id: str, title: Callable[[QueuedMessage], str]) -> QueuedMessage | None:
        """claim(), and note on disk that this message is being sent, before anything leaves. It ends in sent(), in restore()
        (certainly not sent) or in unsure(). If the server stops in between, the note is what tells the owner."""
        with self._lock:
            self._prune()
            q = self._items.get(item_id)
            if q is None:
                return None
            note = {"id": q.id, "at": time.time(), "title": title(q), "to": q.recipients}
            with self._change():
                del self._items[item_id]
                self._uncertain[q.id] = note
                self._sending[q.id] = q
            return q

    def sent(self, q: QueuedMessage) -> None:
        with self._lock:
            self._sending.pop(q.id, None)
            if self._uncertain.pop(q.id, None) is not None:
                self._save_later()

    def unsure(self, q: QueuedMessage) -> None:
        """The connection was lost at a point where the mail server may have accepted the message: the note stays."""
        with self._lock:
            self._sending.pop(q.id, None)

    def uncertain(self) -> list[dict[str, Any]]:
        with self._lock:
            self._prune()
            return sorted((u for k, u in self._uncertain.items() if k not in self._sending), key=lambda u: u["at"])

    def restore(self, q: QueuedMessage) -> None:
        """Put a claimed item back (used when the send itself failed, so the owner can retry)."""
        with self._lock:
            self._sending.pop(q.id, None)
            self._uncertain.pop(q.id, None)
            self._items[q.id] = q
            self._save_later()
