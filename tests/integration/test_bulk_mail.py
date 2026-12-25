"""The sender list, bulk actions and their undo on several messages, through the real imapclient against a real IMAP server."""
import pytest
from imapclient import IMAPClient

from icloud_mcp import mailbulk
from icloud_mcp.config import Settings
from icloud_mcp.mail import MailService
from test_local_stack import ENV, pytestmark, raw, seed  # noqa: F401


@pytest.fixture
def mail(tmp_path, monkeypatch):
    for k, v in {**ENV, "DATA_DIR": str(tmp_path)}.items():
        monkeypatch.setenv(k, v)
    # every third message is from a person, so the shop's uids are runs with gaps between them
    seed([("INBOX", raw(From="Anna <anna@example.org>" if n % 3 == 0 else "Shop <news@example.com>", To="test@icloud.test",
                        Subject=f"Message {n}", Message_ID=f"<m{n}@example.org>"), ()) for n in range(1, 10)])
    return MailService(Settings.from_env())


def test_senders_are_counted_over_several_messages(mail):
    r = mailbulk.senders(mail, "INBOX")
    assert r["scanned"] == 9 and [(g["email"], g["messages"], g["unread"]) for g in r["senders"]] == [
        ("news@example.com", 6, 6), ("anna@example.org", 3, 3)]


@pytest.mark.parametrize("has_move", [True, False], ids=["MOVE", "COPY, like iCloud"])
@pytest.mark.parametrize("action", mailbulk.BULK_ACTIONS)
def test_a_bulk_action_handles_several_messages_and_can_be_undone(mail, monkeypatch, action, has_move):
    if not has_move:
        real = IMAPClient.has_capability
        monkeypatch.setattr(IMAPClient, "has_capability", lambda self, cap: cap != "MOVE" and real(self, cap))
    what = {"from_": "news@example.com", **({"destination": "Archive"} if action == "move" else {})}

    def unread():
        return mail.search("INBOX", unread=True)["total_matches"]

    dry = mailbulk.bulk_action(mail, "INBOX", action, **what)
    assert dry["would_handle"] == 6 and unread() == 9
    done = mailbulk.bulk_action(mail, "INBOX", action, dry_run=False, confirm_token=dry["confirm_token"], **what)
    assert done["done"] == 6 and unread() == 3
    assert mailbulk.bulk_undo(mail, done["action_id"]) == {"undone": True, "restored": 6, "of": 6} and unread() == 9
