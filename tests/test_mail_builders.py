import base64
import email
from email import policy

import pytest

from icloud_mcp.mail import (
    MailError, build_forward, build_message, build_reply, extract_bodies, forward_subject, list_attachments,
    parse_addrs, recipient_allowed, reply_subject,
)
from icloud_mcp.safety import reveal

ME = ("Me Myself", "me@icloud.com")


def parse(raw: str | bytes):
    raw = raw.encode() if isinstance(raw, str) else raw
    return email.message_from_bytes(raw, policy=policy.default)


ORIG = parse(
    "From: Jane Doe <jane@example.org>\r\n"
    "To: Me Myself <me@icloud.com>, Bob <bob@example.org>\r\n"
    "Cc: Carol <carol@example.org>, me@icloud.com\r\n"
    "Subject: Lunch on Friday?\r\n"
    "Date: Sat, 19 Sep 2026 10:05:00 +0200\r\n"
    "Message-ID: <orig@example.org>\r\n"
    "Content-Type: text/plain; charset=utf-8\r\n\r\n"
    "Hi,\r\nAre you free?\r\n\r\nJane\r\n"
)


def test_subject_prefixes():
    assert reply_subject("Hello") == "Re: Hello"
    assert reply_subject("Re: Hello") == "Re: Hello"
    assert reply_subject("RE: Hello") == "RE: Hello"
    assert reply_subject("Antw: Hallo") == "Antw: Hallo"
    assert reply_subject(None) == "Re:"
    assert forward_subject("Hello") == "Fwd: Hello"
    assert forward_subject("FW: Hello") == "FW: Hello"


def test_reply_threading_and_quote():
    r = build_reply(ORIG, sender=ME, body="Yes, noon works.")
    assert r["Subject"] == "Re: Lunch on Friday?"
    assert r["In-Reply-To"] == "<orig@example.org>"
    assert r["References"] == "<orig@example.org>"
    assert [a for _, a in parse_addrs(r["To"])] == ["jane@example.org"]
    assert r["Cc"] is None
    body = r.get_body(("plain",)).get_content()
    assert body.startswith("Yes, noon works.")
    assert "Jane Doe <jane@example.org> wrote:" in body
    assert "> Hi," in body and "> Are you free?" in body
    assert "\n>\n" in body  # blank quoted line


def test_reply_extends_reference_chain():
    o = parse(
        "From: a@x.org\r\nTo: me@icloud.com\r\nSubject: Re: t\r\nMessage-ID: <c@x>\r\n"
        "In-Reply-To: <b@x>\r\nReferences: <a@x> <b@x>\r\n\r\nbody\r\n"
    )
    r = build_reply(o, sender=ME, body="ok")
    assert r["References"] == "<a@x> <b@x> <c@x>"
    assert r["In-Reply-To"] == "<c@x>"
    assert r["Subject"] == "Re: t"


def test_reply_all_excludes_me_and_dedupes():
    r = build_reply(ORIG, sender=ME, body="ok", reply_all=True)
    to = [a for _, a in parse_addrs(r["To"])]
    cc = [a for _, a in parse_addrs(r["Cc"])]
    assert to == ["jane@example.org", "bob@example.org"]
    assert cc == ["carol@example.org"]
    assert "me@icloud.com" not in to + cc


def test_reply_honours_reply_to_and_override():
    o = parse("From: a@x.org\r\nReply-To: list@x.org\r\nTo: me@icloud.com\r\nSubject: s\r\nMessage-ID: <1@x>\r\n\r\nhi\r\n")
    assert [a for _, a in parse_addrs(build_reply(o, sender=ME, body="x")["To"])] == ["list@x.org"]
    r = build_reply(o, sender=ME, body="x", to=[("", "other@y.org")])
    assert [a for _, a in parse_addrs(r["To"])] == ["other@y.org"]


def test_reply_to_own_sent_message_goes_to_original_recipients():
    o = parse("From: me@icloud.com\r\nTo: dave@x.org\r\nSubject: s\r\nMessage-ID: <1@x>\r\n\r\nhi\r\n")
    assert [a for _, a in parse_addrs(build_reply(o, sender=ME, body="ping")["To"])] == ["dave@x.org"]


OWN = {"me@icloud.com", "me@me.com", "work@example.com"}


@pytest.mark.parametrize("headers,to,cc", [
    ("From: jane@example.org\r\nTo: me@icloud.com, work@example.com, bob@example.org\r\nCc: me@me.com, carol@example.org", ["jane@example.org", "bob@example.org"],
     ["carol@example.org"]),
    ("From: work@example.com\r\nTo: me@icloud.com, bob@example.org", ["bob@example.org"], []),          # a message I sent
    ("From: work@example.com\r\nTo: me@icloud.com", ["work@example.com"], []),                          # one I sent to myself
])
def test_reply_all_leaves_out_every_address_of_the_owner(headers, to, cc):
    r = build_reply(parse(headers + "\r\nSubject: s\r\nMessage-ID: <1@x>\r\n\r\nhi\r\n"), sender=ME, body="ok", reply_all=True, own=OWN)
    assert [a for _, a in parse_addrs(r["To"])] == to and [a for _, a in parse_addrs(r["Cc"] or "")] == cc


def test_an_own_address_passed_explicitly_stays():
    r = build_reply(ORIG, sender=ME, body="ok", to=[("", "bob@example.org"), ("", "work@example.com")], cc=[("", "me@me.com")], own=OWN)
    assert [a for _, a in parse_addrs(r["To"])] == ["bob@example.org", "work@example.com"]
    assert [a for _, a in parse_addrs(r["Cc"])] == ["me@me.com"]


def test_reply_html_is_multipart_alternative_with_blockquote():
    r = build_reply(ORIG, sender=ME, body="plain", body_html="<p>rich</p>")
    assert r.get_content_type() == "multipart/alternative"
    html = r.get_body(("html",)).get_content()
    assert "<p>rich</p>" in html and "<blockquote" in html and "Are you free?" in html


def test_reply_without_quote():
    r = build_reply(ORIG, sender=ME, body="short", quote=False)
    assert "wrote:" not in r.get_body(("plain",)).get_content()


def _quotes(text, html=None):
    """The quote of a reply to a mail with this text, as (plain text, HTML)."""
    o = email.message.EmailMessage()
    o["From"], o["To"], o["Subject"], o["Message-ID"] = "Jane <jane@example.org>", "me@icloud.com", "Order", "<o@example.org>"
    o.set_content(text)
    o.add_alternative(html or f"<p>{text}</p>", subtype="html")
    return extract_bodies(build_reply(parse(o.as_bytes()), sender=ME, body="Thanks", body_html="<p>Thanks</p>"))


def test_reply_quotes_without_stray_zero_width_spaces():
    text, html = _quotes("Two items:\n\u200bColour: red\n\u200b\n\ufeffSize:\u200b 7\n", "<p>\u200bColour: red</p><p>\ufeffSize:\u200b 7</p>")
    assert "> Two items:\n> Colour: red\n>\n> Size: 7\n" in text and "<p>Colour: red</p><p>Size: 7</p>" in html
    assert reveal(text) == text            # so the approval page has nothing to warn about


@pytest.mark.parametrize("words", [
    "\u1781\u17d2\u1789\u17bb\u17c6\u200b\u1791\u17c5", "\u0e44\u0e1b\u200b\u0e1a\u0e49\u0e32\u0e19",                 # Khmer and Thai: where a line may break
    "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645", "\u2067\u05e9\u05dc\u05d5\u05dd\u2069 (1)", "\u200f\u05e9\u05dc\u05d5\u05dd",   # a joiner, an isolate, a mark
    "\u2764\ufe0f\u200d\U0001f525", "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",         # a joined emoji and the flag of England
], ids=["khmer", "thai", "persian", "isolate", "mark", "emoji", "flag"])
def test_reply_quotes_what_scripts_and_emoji_need(words):
    text, html = _quotes(words)
    assert f"> {words}\n" in text and f"<p>{words}</p>" in html


def test_text_hidden_in_a_quote_still_shows():
    text, _ = _quotes("Hello" + "".join(chr(0xE0000 + ord(c)) for c in "code"))
    assert "\u27e8U+E0063\u27e9" in reveal(text)


def test_signature_precedes_quote():
    r = build_reply(ORIG, sender=ME, body="hi", signature="Alex")
    text = r.get_body(("plain",)).get_content()
    assert text.index("-- \nAlex") < text.index("wrote:")


def test_forward_block_and_attachments():
    att = base64.b64encode(b"%PDF-1.4 fake").decode()
    m = email.message.EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"], m["Date"] = "Jane <jane@x.org>", "me@icloud.com", "Report", "<r@x>", "Sat, 19 Sep 2026 10:05:00 +0200"
    m.set_content("see attached")
    m.add_attachment(base64.b64decode(att), maintype="application", subtype="pdf", filename="q3.pdf")
    original = parse(m.as_bytes())
    f = build_forward(original, sender=ME, to=[("", "boss@x.org")], note="FYI")
    assert f["Subject"] == "Fwd: Report"
    assert f["In-Reply-To"] is None
    text = f.get_body(("plain",)).get_content()
    assert text.startswith("FYI") and "---------- Forwarded message" in text and "From: Jane <jane@x.org>" in text and "see attached" in text
    atts = list_attachments(f)
    assert [a["filename"] for a in atts] == ["q3.pdf"]
    assert f.get_content_type() == "multipart/mixed"


def test_build_message_attachments_unicode_and_bcc():
    att = {"filename": "hello.txt", "content_base64": base64.b64encode("héllo".encode()).decode()}
    m = build_message(
        sender=("Alex Álì", "me@icloud.com"), to=[("", "a@x.org")], bcc=[("", "hidden@x.org")], subject="Grüße – test",
        text="Café ☕", attachments=[att],
    )
    parsed = parse(m.as_bytes())
    assert parsed["Subject"] == "Grüße – test"
    assert parsed["Bcc"] == "hidden@x.org"  # kept for the Sent copy; smtplib strips it on the wire
    assert extract_bodies(parsed)[0].strip() == "Café ☕"
    assert list_attachments(parsed)[0]["filename"] == "hello.txt"
    assert parsed["Message-ID"].endswith("@icloud.com>")


EML = b"To: Support <help@example.org>\r\nSubject: Login codes\r\nX-Unsent: 1\r\n\r\nHi team,\r\nthe code never arrives.\r\n"


def test_an_eml_file_attachment_goes_out_as_the_file_it_is():
    """A file the caller attaches is never sent as message structure, so an .eml goes out as
    application/octet-stream, byte for byte, and is listed as the attachment it is. A forwarded
    message/rfc822 part still goes out as the mail it is, in the next test."""
    m = build_message(sender=ME, to=[("", "a@x.org")], subject="s", text="see attached",
                      attachments=[{"filename": "Support.eml", "content_type": "message/rfc822",
                                    "content_base64": base64.b64encode(EML).decode()}])
    got = next(parse(m.as_bytes(policy=policy.SMTP)).iter_attachments())
    assert got.get_content_type() == "application/octet-stream" and got.get_filename() == "Support.eml"
    assert got.get_content() == EML
    assert [a["filename"] for a in list_attachments(parse(m.as_bytes()))] == ["Support.eml"]


def carrying(inner: bytes, filename: str = "Support.eml"):
    """A received message with `inner` attached as message/rfc822."""
    return parse(b"From: jane@x.org\r\nTo: me@icloud.com\r\nSubject: Fwd\r\nMIME-Version: 1.0\r\n"
                 b"Content-Type: multipart/mixed; boundary=\"b\"\r\n\r\n--b\r\nContent-Type: text/plain\r\n\r\nsee attached\r\n"
                 b"--b\r\nContent-Type: message/rfc822\r\nContent-Disposition: attachment; filename=\"" + filename.encode()
                 + b"\"\r\n\r\n" + inner + b"\r\n--b--\r\n")


def test_a_forwarded_eml_goes_out_as_the_mail_it_is():
    """A forwarded .eml (message/rfc822) is attached unencoded, as RFC 2046 asks, and reads back as the same
    mail. Before, the part was written base64 and attachment_bytes raised AttributeError on it."""
    from icloud_mcp.mail import attachment_bytes
    f = build_forward(carrying(EML), sender=ME, to=[("", "boss@x.org")])
    part = next(f.iter_attachments())
    assert part.get_content_type() == "message/rfc822" and part["Content-Transfer-Encoding"] != "base64"
    assert parse(attachment_bytes(part))["X-Unsent"] == "1"
    got = next(parse(f.as_bytes(policy=policy.SMTP)).iter_attachments())
    assert got.get_filename() == "Support.eml"
    inner = parse(attachment_bytes(got))
    assert inner["Subject"] == "Login codes" and "the code never arrives." in inner.get_content()
    assert [a["filename"] for a in list_attachments(parse(f.as_bytes()))] == ["Support.eml"]


def test_another_message_type_goes_out_as_a_file():
    m = build_message(sender=ME, to=[("", "a@x.org")], subject="s", text="x",
                      attachments=[{"filename": "part.bin", "content_type": "message/partial", "content_base64": base64.b64encode(b"abc").decode()}])
    part = next(m.iter_attachments())
    assert part.get_content_type() == "application/octet-stream" and part.get_content() == b"abc"


def test_a_base64_eml_from_another_program_reads_as_its_bytes():
    """Another program may encode an attached mail base64, which RFC 2046 forbids; attachment_bytes gives its real bytes."""
    from icloud_mcp.mail import attachment_bytes
    raw = (b"From: a@x.org\r\nTo: me@icloud.com\r\nSubject: s\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n"
           b"--b\r\nContent-Type: text/plain\r\n\r\nhi\r\n--b\r\nContent-Type: message/rfc822\r\nContent-Transfer-Encoding: base64\r\n"
           b"Content-Disposition: attachment; filename=x.eml\r\n\r\n" + base64.b64encode(EML) + b"\r\n--b--\r\n")
    assert attachment_bytes(next(parse(raw).iter_attachments())) == EML


# A signed mail as it arrived: a DKIM-Signature too long for one folded line, an encoded-word subject, odd spacing
# after a colon, an 8bit body. Parsing and re-rendering it refolds the signature and re-encodes the subject.
SIGNED_EML = (
    b"From:   \"Sender, S.\"   <sender@example.org>  (the sender)\r\n"
    b"To:rcpt@example.net\r\n"
    b"Subject: =?UTF-8?B?Q2Fmw6kgb3BlbmluZyBob3VycyBmb3IgdGhlIHdob2xlIGZhbWlseSB0aGlzIHdlZWtlbmQ=?=\r\n"
    b"DKIM-Signature: v=1; a=rsa-sha256; c=simple/simple; d=example.org; s=sel1; t=1764583200; "
    b"h=from:to:subject:date:mime-version:content-type; bh=47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=; "
    b"b=XYZabc+/0123XYZabc+/0123XYZabc+/0123XYZabc+/0123==\r\n"
    b"Date: Mon, 1 Dec 2026 10:00:00 +0100 (CET)\r\n"
    b"MIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: 8bit\r\n\r\n"
    b"Caf\xc3\xa9 body.\r\n"
)


def test_an_attached_eml_keeps_its_original_bytes():
    """The attached mail goes out byte for byte, so a signature over its headers still verifies."""
    from email.message import EmailMessage

    from icloud_mcp.mail import add_file, attachment_bytes
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "me@icloud.com", "boss@x.org", "fwd"
    m.set_content("see attached")
    add_file(m, SIGNED_EML, "message/rfc822", "orig.eml")
    assert attachment_bytes(next(m.iter_attachments())) == SIGNED_EML
    assert SIGNED_EML in m.as_bytes(policy=policy.SMTP)
    assert list_attachments(m) == [{"index": 0, "filename": "orig.eml", "content_type": "message/rfc822",
                                    "size": len(SIGNED_EML), "inline": False, "content_id": None}]


def test_a_forwarded_signed_eml_keeps_its_signed_headers():
    """Forwarding must not refold the DKIM-Signature or re-encode the subject it covers."""
    from icloud_mcp.mail import attachment_bytes
    signed_lines = [line for line in SIGNED_EML.split(b"\r\n") if line.startswith((b"DKIM-Signature:", b"Subject:"))]
    received = next(carrying(SIGNED_EML, "orig.eml").iter_attachments())
    assert all(line in attachment_bytes(received) for line in signed_lines)
    f = build_forward(carrying(SIGNED_EML, "orig.eml"), sender=ME, to=[("", "boss@x.org")])
    assert all(line in f.as_bytes(policy=policy.SMTP) for line in signed_lines)


def nested_eml(levels: int) -> bytes:
    inner = b"From: a@example.org\r\nSubject: level 0\r\n\r\nbody\r\n"
    for i in range(1, levels + 1):
        inner = (b"From: a@example.org\r\nSubject: level %d\r\nMIME-Version: 1.0\r\n"
                 b"Content-Type: multipart/mixed; boundary=\"b%d\"\r\n\r\n--b%d\r\nContent-Type: text/plain\r\n\r\nx\r\n"
                 b"--b%d\r\nContent-Type: message/rfc822\r\nContent-Disposition: attachment; filename=\"n.eml\"\r\n\r\n"
                 % (i, i, i, i)) + inner + (b"\r\n--b%d--\r\n" % i)
    return inner


def test_a_deeply_nested_eml_is_refused_cleanly():
    """Nesting without bound recursed until RecursionError when the mail was written out or read back; now it is
    a MailError the caller can act on. A few levels, as real forwarded mail has, still go through."""
    from email.message import EmailMessage

    from icloud_mcp.mail import add_file, attachment_bytes
    deep = carrying(nested_eml(30), "n.eml")
    with pytest.raises(MailError, match="nests messages"):
        attachment_bytes(next(deep.iter_attachments()))
    with pytest.raises(MailError, match="nests messages"):
        build_forward(deep, sender=ME, to=[("", "boss@x.org")])
    m = EmailMessage()
    m.set_content("see attached")
    with pytest.raises(MailError, match="nests messages"):
        add_file(m, nested_eml(300), "message/rfc822", "n.eml")
    add_file(m, nested_eml(3), "message/rfc822", "n.eml")
    assert next(parse(m.as_bytes(policy=policy.SMTP)).iter_attachments()).get_content_type() == "message/rfc822"


def test_html_only_original_is_quoted_as_text():
    o = parse("From: a@x.org\r\nTo: me@icloud.com\r\nSubject: s\r\nMessage-ID: <1@x>\r\nContent-Type: text/html\r\n\r\n<html><body><p>Hello <b>there</b></p></body></html>\r\n")
    r = build_reply(o, sender=ME, body="ok")
    assert "> Hello **there**" in r.get_body(("plain",)).get_content()


def test_header_injection_rejected():
    with pytest.raises(MailError):
        build_message(sender=ME, to=[("", "a@x.org")], subject="hi\r\nBcc: evil@x.org", text="x")


def test_recipient_allowlist():
    assert recipient_allowed("anyone@x.org", ())
    assert recipient_allowed("a@x.org", ("a@x.org",))
    assert recipient_allowed("b@x.org", ("@x.org",))
    assert recipient_allowed("b@x.org", ("x.org",))
    assert not recipient_allowed("b@y.org", ("x.org", "a@y.org"))
