"""Only real drafts go out through mail_send_draft, and the approval pages say where replies go."""
import pytest

import test_drafts_and_folders as drafts
from icloud_mcp.mail import MailError
from test_dashboard import client, signed_in, web as dashboard_web  # noqa: F401
from test_outbox import PASSWORD, client as outbox_client, env, web  # noqa: F401

draft_env = drafts.env


def test_received_mail_moved_into_drafts_is_not_a_draft(draft_env):
    svc, imap, sent = draft_env
    uid = imap.add("Drafts", drafts.draft_bytes(), (b"\\Seen",))
    with pytest.raises(MailError, match="not a saved draft"):
        svc.send_draft(uid, uidvalidity=7)
    with pytest.raises(MailError, match="not a saved draft"):
        svc.update_draft(uid, uidvalidity=7, subject="Mine now")
    assert not sent


REPLY_TO = (b"From: me@icloud.com\r\nTo: bob@example.org\r\nReply-To: Other <other@example.net>\r\nSubject: Hello\r\n\r\nHi\r\n")


async def test_the_outbox_page_shows_where_replies_go(web):  # noqa: F811
    app, _, mail, _, _ = web
    mail.outbox.add(REPLY_TO, ["bob@example.org"], None)
    async with outbox_client(app) as c:
        assert "other@example.net" in (await c.post("/outbox", data={"password": PASSWORD})).text


async def test_the_dashboard_shows_where_replies_go(dashboard_web):  # noqa: F811
    app, mcp, _, _ = dashboard_web()
    mcp._icloud_dashboard.sources["mail"].mail.outbox.add(REPLY_TO, ["bob@example.org"], None)
    async with client(app) as c:
        await signed_in(c)
        assert "other@example.net" in (await c.get("/dashboard/approvals")).text
