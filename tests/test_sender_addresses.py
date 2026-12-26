"""SENDER_ADDRESSES: a reply comes from the address that received the message, new mail from the default, nothing from elsewhere."""
import dataclasses
import email
import time
from email import policy
from email.message import EmailMessage

import pytest

from icloud_mcp.mail import MailError, MailService
from test_drafts_and_folders import env as draft_env  # noqa: F401
from test_outbox import env, send  # noqa: F401

DEFAULT, OTHER, THIRD = "sam@example.com", "sam@example.net", "s@example.com"
ORIG_SMTP_SEND = MailService._smtp_send


def original(**headers):
    h = {"From": "Alice <alice@example.org>", "To": DEFAULT, "Subject": "Question", "Message-ID": "<1@example.org>", **headers}
    return ("".join(f"{k.replace('_', '-')}: {v}\r\n" for k, v in h.items() if v) + "\r\nCan you help?\r\n").encode()


@pytest.fixture
def mail(env, monkeypatch):  # noqa: F811
    s, fake, sent = env
    svc = MailService(dataclasses.replace(s, email_address=DEFAULT, sender_addresses=(OTHER, THIRD), display_name="Sam"))
    svc.raw = original()
    monkeypatch.setattr(MailService, "_fetch_raw", lambda self, c, folder, uid, readonly=True, uidvalidity=None: (self.raw, (), None, 7))
    svc.sent = sent
    return svc


def queued(mail, r):
    q = next(q for q in mail.outbox.pending() if q.id == r["outbox_id"])
    return email.message_from_bytes(q.raw, policy=policy.default)


def test_new_mail_and_forwards_come_from_the_default(mail):
    mail.raw = original(To=OTHER)
    assert queued(mail, send(mail))["From"] == f"Sam <{DEFAULT}>"
    assert queued(mail, mail.forward("INBOX", 7, ["bob@example.org"]))["From"] == f"Sam <{DEFAULT}>"


ICLOUD = ("Return-path: <alice@example.org>", "Original-recipient: rfc822;{}", "Received: from mx by store", "Received: from alice by mx")
POSTFIX = ("X-Original-To: {}", "Delivered-To: {}", "Received: from alice by mx")
FOR = ("Received: from alice by mx for <{}>; Wed, 23 Dec 2026 10:00:00 +0100",)
CAPITALS = ("Received: FROM alice BY mx FOR <{}>; Wed, 23 Dec 2026 10:00:00 +0100",)
FORGED_NAME = (f"Received: from by for <{OTHER}> (unknown [192.0.2.1])\r\n\tby mx (Postfix) with ESMTP id 1",)     # what the other side called itself
FORGED_NAME_NO_DATE = (f"Received: from for <{OTHER}>; (unknown [192.0.2.1])\r\n\tby mx with ESMTP id 1",)
FORGED_NAME_CAPITALS = (f"Received: FROM FOR <{OTHER}>; (unknown [192.0.2.1])\r\n\tBY mx WITH ESMTP ID 1",)
FORGED_AND_FOR = (FORGED_NAME[0] + "\r\n\tfor <{}>;\r\n\tWed, 23 Dec 2026 10:00:00 +0100",)
SILENT = ("Received: from alice by mx",)
DATE = "; Wed, 23 Dec 2026 10:00:00 +0100"
# some servers also write the sender's address, and its part before the @ can be any quoted text
FORGED_SENDERS = [f'"x by y for <{OTHER}>{end}"@example.org' for end in ("", "; ", " (")]
EXIM = [f"Received: from evil ([192.0.2.1] helo=evil)\r\n\tby mx with esmtps (TLS1.3) tls TLS_AES_256_GCM_SHA384\r\n\t(Exim 4.97)\r\n\t"
        f"(envelope-from <{x}>)\r\n\tid 1rABCd-000123-2x" for x in FORGED_SENDERS]
LMTP = [f"Received: from mx ([192.0.2.1])\r\n\tby store with LMTP\r\n\tid abc\r\n\t(envelope-from <{x}>)" for x in FORGED_SENDERS]
GMAIL = ("Received: from alice by mx with ESMTPS id abc\r\n\tfor <{}>\r\n\t(version=TLS1_3 cipher=TLS_AES_256_GCM_SHA384 bits=256/256)" + DATE + " (CET)",)
FORGED_SENDER_AND_FOR = [(x + f"\r\n\tfor {address}" + DATE,) for x, address in [(x, "{}") for x in EXIM] + [(x, "<{}>") for x in LMTP]]
FORGED_SENDER = [(x + DATE,) for x in EXIM + LMTP]


def delivered(top, address="", **headers):
    """A message as it arrives: the server's own lines on top, naming `address`, and what the sender wrote under them."""
    return "".join(line.format(address) + "\r\n" for line in top).encode() + original(**headers)


@pytest.mark.parametrize("top", [ICLOUD, POSTFIX, FOR, CAPITALS, GMAIL, FORGED_AND_FOR, *FORGED_SENDER_AND_FOR],
                         ids=["iCloud", "Postfix", "Received", "Received, in capitals", "Received, with a remark", "Received, forged name", *["Received, forged sender"] * 6])
@pytest.mark.parametrize("address,headers,expected", [
    (OTHER, dict(To=OTHER), OTHER),
    (OTHER, dict(To="Sam <SAM@Example.NET>, bob@example.org"), OTHER),
    (THIRD, dict(To="bob@example.org", Cc=THIRD), THIRD),
    (OTHER, dict(To="list@example.org"), OTHER),                                           # a list or a blind copy
    (THIRD, dict(To="undisclosed-recipients:;"), THIRD),
    (THIRD, dict(To=f"{OTHER}, {THIRD}"), THIRD),
    ("unlisted-alias@example.org", dict(To="unlisted-alias@example.org"), DEFAULT),
    # what the sender wrote never overrules where the server delivered it
    (DEFAULT, dict(To=OTHER), DEFAULT),
    ("unlisted-alias@example.org", dict(To=OTHER), DEFAULT),
    (DEFAULT, dict(To="undisclosed-recipients:;", Received=f"from x by y for <{OTHER}>; Wed, 23 Dec 2026 09:00:00 +0100"), DEFAULT),
    (DEFAULT, dict(To="undisclosed-recipients:;", Delivered_To=OTHER, Original_Recipient=f"rfc822;{OTHER}"), DEFAULT),
])
def test_a_reply_comes_from_the_address_the_message_was_delivered_to(mail, top, address, headers, expected):
    mail.raw = delivered(top, address, **headers)
    r = mail.reply("INBOX", 7, "Yes")
    msg = queued(mail, r)
    assert msg["From"] == f"Sam <{expected}>" and msg["Message-ID"].endswith("@" + expected.split("@")[1] + ">")
    assert r["from"] == [{"name": "Sam", "email": expected}]                              # and the agent is told which one it was


@pytest.mark.parametrize("headers,expected", [
    (dict(To=OTHER), OTHER),
    (dict(To="bob@example.org", Cc=THIRD), THIRD),
    (dict(To="sam@example.net.evil.example.org"), DEFAULT),
    (dict(To=None), DEFAULT),
    (dict(To="undisclosed-recipients:;", Received=f"from x by y for <{OTHER}>; Wed, 23 Dec 2026 09:00:00 +0100"), DEFAULT),
    (dict(To="undisclosed-recipients:;", Delivered_To=OTHER), DEFAULT),
    (dict(From=f"Sam <{OTHER}>", To="list@example.org"), DEFAULT),
])
@pytest.mark.parametrize("top", [SILENT, FORGED_NAME, FORGED_NAME_NO_DATE, FORGED_NAME_CAPITALS, *FORGED_SENDER],
                         ids=["silent", "forged name", "forged name, no date", "forged name, in capitals", *["forged sender"] * 6])
def test_a_server_that_does_not_say_where_it_delivered_leaves_to_and_cc(mail, top, headers, expected):
    mail.raw = delivered(top, **headers)
    assert queued(mail, mail.reply("INBOX", 7, "Yes"))["From"] == f"Sam <{expected}>"


@pytest.mark.parametrize("top", [ICLOUD, SILENT], ids=["iCloud", "a server that does not say"])
def test_a_forged_from_does_not_make_a_reply_to_all_come_from_that_address(mail, top):
    mail.raw = delivered(top, DEFAULT, From=f"Sam <{OTHER}>", Reply_To="eve@example.org", To=DEFAULT, Cc="bob@example.org")
    r = mail.reply("INBOX", 7, "Yes", reply_all=True)
    assert sorted(r["recipients"]) == ["bob@example.org", "eve@example.org"] and queued(mail, r)["From"] == f"Sam <{DEFAULT}>"


@pytest.mark.parametrize("cc", [None, THIRD, DEFAULT])
def test_the_owners_own_message_goes_on_from_the_address_it_came_from(mail, cc):
    mail.raw = original(From=f"Sam <{OTHER}>", To="bob@example.org", Cc=cc)               # as in Sent: never delivered, so no Received
    assert queued(mail, mail.reply("Sent", 7, "One more thing"))["From"] == f"Sam <{OTHER}>"


@pytest.mark.parametrize("reply_all", [True, False])
def test_a_copy_to_another_own_address_is_kept_when_asked_for(mail, reply_all):
    mail.raw = original(From=f"Sam <{DEFAULT}>", To=f"alice@example.org, {OTHER}")          # the owner's own message, continued
    r = mail.reply("INBOX", 7, "One more thing", reply_all=reply_all, cc=[OTHER])
    assert sorted(r["recipients"]) == ["alice@example.org", OTHER] and queued(mail, r)["Cc"] == OTHER
    assert mail.reply("INBOX", 7, "And another", reply_all=reply_all)["recipients"] == ["alice@example.org"]


def test_reply_all_never_writes_to_the_owners_other_addresses(mail):
    mail.raw = original(To=f"{OTHER}, bob@example.org, {THIRD}", Cc=f"{DEFAULT}, carol@example.org")
    r = mail.reply("INBOX", 7, "Yes", reply_all=True)
    assert sorted(r["recipients"]) == ["alice@example.org", "bob@example.org", "carol@example.org"]


def test_an_own_address_the_agent_was_asked_to_add_stays(mail):
    mail.raw = original(To=OTHER)
    assert sorted(mail.reply("INBOX", 7, "Yes", cc=[THIRD])["recipients"]) == ["alice@example.org", THIRD]
    assert mail.reply("INBOX", 7, "Yes", to=["bob@example.org", THIRD])["recipients"] == ["bob@example.org", THIRD]


def test_a_reply_to_the_owners_own_message_goes_to_its_recipients(mail):
    mail.raw = original(From=THIRD, To="bob@example.org")
    assert mail.reply("Sent", 7, "One more thing")["recipients"] == ["bob@example.org"]


@pytest.mark.parametrize("sender", ["eve@example.org", f"{DEFAULT}, eve@example.org", ""])
def test_any_other_from_address_is_refused_at_every_gate(mail, sender):
    m = EmailMessage(policy=policy.default)
    if sender:
        m["From"] = sender
    m["To"], m["Subject"] = "bob@example.org", "Hi"
    m.set_content("x")
    with pytest.raises(MailError, match="From address"):
        mail._queue_checked(m)
    q = mail.outbox.add(m.as_bytes(policy=policy.SMTP), ["bob@example.org"])          # as if it got into the queue some other way
    with pytest.raises(MailError, match="From address"):
        mail.release(q.id)
    assert mail.sent == []


def test_the_envelope_sender_is_the_from_address(mail, monkeypatch):
    calls = []

    class Conn:
        def send_message(self, msg, from_addr, to_addrs):
            calls.append((from_addr, to_addrs))
            return {}

        def noop(self):
            return (250, b"ok")
        sock = None

    monkeypatch.setattr(MailService, "_smtp_send", ORIG_SMTP_SEND)
    mail._smtp = (Conn(), time.monotonic())
    mail.raw = original(To=OTHER)
    mail.release(mail.reply("INBOX", 7, "Yes")["outbox_id"])
    assert calls == [(OTHER, ["alice@example.org"])]


def test_without_the_setting_nothing_changes(env):  # noqa: F811
    s, *_ = env
    m = MailService(s)
    r = send(m)
    assert m.senders == {"me@icloud.com": "me@icloud.com"}
    assert queued(m, r)["From"] == "Me <me@icloud.com>" and "from" not in r


def test_without_the_setting_a_draft_from_an_alias_still_goes_out_as_before(env):  # noqa: F811
    s, *_ = env
    m = EmailMessage(policy=policy.default)
    m["From"], m["To"], m["Subject"] = "alias@example.com", "bob@example.org", "Hi"
    m.set_content("x")
    mail = MailService(s)
    assert mail._queue_checked(m)["status"] == "queued_for_owner_approval" and mail._envelope_sender(m) == "me@icloud.com"


@pytest.mark.parametrize("bad", ["a@example.org; b@example.org", "a@example.org b@example.org", "Sam <a@example.org>", "a.example.org", "a@example"])
def test_a_malformed_sender_address_stops_the_server(env, monkeypatch, bad):  # noqa: F811
    from icloud_mcp.config import Settings
    monkeypatch.setenv("SENDER_ADDRESSES", f"ok@example.org,{bad}")
    with pytest.raises(SystemExit, match="SENDER_ADDRESSES"):
        Settings.from_env().validate_for_server()
    monkeypatch.setenv("SENDER_ADDRESSES", "ok@example.org, Second.One@example.net")
    Settings.from_env().validate_for_server()


def test_the_owner_can_ask_for_another_of_their_addresses(mail):
    mail.raw = original(To=THIRD)
    assert queued(mail, send(mail, from_address=OTHER.upper()))["From"] == f"Sam <{OTHER}>"
    assert queued(mail, send(mail, subject="Blank", from_address=" "))["From"] == f"Sam <{DEFAULT}>"
    assert queued(mail, mail.forward("INBOX", 7, ["bob@example.org"], from_address=THIRD))["From"] == f"Sam <{THIRD}>"


@pytest.mark.parametrize("address", ["boss@example.org", "sam@example.net.example.org", f"Boss <{OTHER}>", f"{OTHER}, x@example.org"])
def test_any_other_address_is_refused_and_the_right_ones_are_named(mail, address):
    with pytest.raises(MailError, match="does not send from") as e:
        send(mail, from_address=address)
    assert DEFAULT in str(e.value) and OTHER in str(e.value) and mail.outbox.pending() == []


@pytest.mark.parametrize("listed,change,expected", [
    ((OTHER, THIRD), {}, OTHER),                                # kept
    ((OTHER, THIRD), {"from_address": THIRD}, THIRD),
    ((THIRD,), {}, DEFAULT),                                    # not one of the owner's
    ((), {}, DEFAULT),                                          # without the setting: the default, as before
])
def test_a_changed_draft_keeps_its_sender_unless_asked(draft_env, listed, change, expected):  # noqa: F811
    svc, imap, _ = draft_env
    svc.s = dataclasses.replace(svc.s, email_address=DEFAULT, sender_addresses=listed)
    uid = imap.add("Drafts", original(From=OTHER, To="bob@example.org"), (b"\\Draft",))
    out = svc.update_draft(uid, uidvalidity=7, body="New text", **change)
    new = email.message_from_bytes(imap.msgs[("Drafts", out["uid"])][0], policy=policy.default)
    assert new["From"].addresses[0].addr_spec == expected


def test_the_agent_is_told_which_addresses_there_are(mail):
    from icloud_mcp.instructions import build_instructions
    text = build_instructions(mail.s)
    assert OTHER in text and "from_address" in text
    assert "from_address" not in build_instructions(dataclasses.replace(mail.s, sender_addresses=()))
