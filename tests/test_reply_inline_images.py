"""A reply's HTML quote carries the original's referenced inline (cid:) images."""
import contextlib
from email import message_from_bytes, policy
from email.message import EmailMessage
from types import SimpleNamespace

import pytest

import icloud_mcp.mail as mail_mod
from icloud_mcp.mail import build_reply
from test_auto_html_wiring import last, make  # noqa: F401  (make is a fixture)

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100


def _orig(html_body, inline=(), attach=()):
    """inline: (cid header value, bytes); attach: (filename, bytes)."""
    m = EmailMessage()
    m["From"] = "Anna <anna@example.org>"
    m["To"] = "me@example.com"
    m["Subject"] = "Q"
    m["Message-ID"] = "<o1@example.org>"
    m["Date"] = "Tue, 15 Dec 2026 10:00:00 +0000"
    m.set_content("Are you free?")
    m.add_alternative(html_body, subtype="html")
    for cid, data in inline:
        m.get_body(("html",)).add_related(data, "image", "png", cid=cid, disposition="inline")
    for name, data in attach:
        m.add_attachment(data, maintype="application", subtype="pdf", filename=name)
    return m


def _reply(orig, cap=5 * 1024 * 1024, **kw):
    return build_reply(orig, sender=("Me", "me@example.com"), body="Yes", body_html="<div>Yes</div>", max_attachment_bytes=cap, **kw)


def _html(r):
    return r.get_body(preferencelist=("html",)).get_content()


def _related(r):
    h = r.get_body(("html",))
    return h if h.get_content_type() == "multipart/related" else None


def _carried(r):
    rel = [p for p in r.walk() if p.get("Content-ID")]
    return [(p["Content-ID"], p.get_content_type(), p.get_content_disposition(), p.get_content()) for p in rel]


def test_cid_logo_is_kept_and_carried_inline():
    r = _reply(_orig('<html><body><p>Hi</p><img src="cid:logo@x"></body></html>', inline=[("<logo@x>", PNG)]))
    assert r.get_content_type() == "multipart/alternative"
    rel = [p for p in r.iter_parts() if p.get_content_type() == "multipart/related"]
    assert len(rel) == 1
    kids = list(rel[0].iter_parts())
    assert kids[0].get_content_type() == "text/html" and kids[1].get_content_type() == "image/png"
    assert _carried(r) == [("<logo@x>", "image/png", "inline", PNG)]
    assert '<img src="cid:logo@x">' in kids[0].get_content()
    assert r.get_body(("plain",)).get_content().startswith("Yes")


def test_unreferenced_inline_and_ordinary_attachment_not_carried():
    o = _orig('<body><img src="cid:a@x"></body>', inline=[("<a@x>", PNG), ("<unused@x>", PNG + b"2")], attach=[("f.pdf", b"%PDF" * 10)])
    r = _reply(o)
    assert [c[0] for c in _carried(r)] == ["<a@x>"]
    assert not any(p.get_filename() for p in r.walk())


def test_cid_matching_variants():
    o = _orig('<body><img src=\'CID:Logo@X\'><img SRC = "cid:a%40b"><img src=cid:plain@x></body>',
              inline=[("<logo@x>", PNG), ("<a@b>", PNG + b"1"), ("<plain@x>", PNG + b"2")])
    r = _reply(o)
    assert sorted(c[0] for c in _carried(r)) == ["<a@b>", "<logo@x>", "<plain@x>"]
    assert _html(r).lower().count("cid:") == 3


def test_cap_exceeded_drops_that_image_keeps_others():
    big, small = b"B" * 600, b"s" * 100
    o = _orig('<body><img src="cid:big@x"><img src="cid:small@x"></body>', inline=[("<big@x>", big), ("<small@x>", small)])
    r = _reply(o, cap=300)
    assert [c[0] for c in _carried(r)] == ["<small@x>"]
    h = _html(r)
    assert "cid:big@x" not in h and "cid:small@x" in h


def test_cap_is_a_running_total():
    o = _orig('<body><img src="cid:a@x"><img src="cid:b@x"></body>', inline=[("<a@x>", b"a" * 200), ("<b@x>", b"b" * 200)])
    r = _reply(o, cap=300)
    assert [c[0] for c in _carried(r)] == ["<a@x>"]
    assert "cid:b@x" not in _html(r)


def test_missing_part_is_dropped():
    r = _reply(_orig('<body><img src="cid:gone@x"><img src="https://e.org/p.png"></body>'))
    assert "cid:" not in _html(r) and "https://e.org/p.png" in _html(r)
    assert _related(r) is None and _carried(r) == []


def test_same_cid_twice_carried_once():
    r = _reply(_orig('<body><img src="cid:a@x"><img src="cid:a@x"></body>', inline=[("<a@x>", PNG)]))
    assert len(_carried(r)) == 1 and _html(r).count("cid:a@x") == 2


def test_attachments_still_wrap_in_mixed():
    r = _reply(_orig('<body><img src="cid:a@x"></body>', inline=[("<a@x>", PNG)]),
               attachments=[{"filename": "n.txt", "content_base64": "aGk="}])
    assert r.get_content_type() == "multipart/mixed"
    assert [p.get_content_type() for p in r.iter_parts()][0] == "multipart/alternative"
    assert [c[0] for c in _carried(r)] == ["<a@x>"]


def test_plain_original_and_quote_false_unchanged():
    m = EmailMessage()
    m["From"] = "Anna <anna@example.org>"
    m["Message-ID"] = "<o2@example.org>"
    m.set_content("Are you free?")
    r = _reply(m)
    assert r.get_content_type() == "multipart/alternative" and _related(r) is None
    r = _reply(_orig('<body><img src="cid:a@x"></body>', inline=[("<a@x>", PNG)]), quote=False)
    assert _related(r) is None and _carried(r) == []


def test_skeleton_original_carries_nothing():
    o = _orig('<body><img src="cid:a@x"></body>', inline=[("<a@x>", PNG)])
    o._icloud_skeleton = True
    r = _reply(o)
    assert _carried(r) == [] and "cid:" not in _html(r)


def test_linear_with_many_references():
    import time
    t0 = time.monotonic()
    _reply(_orig("<body>" + '<img src="cid:a@x">' * 20000 + "</body>", inline=[("<a@x>", PNG)]))
    assert time.monotonic() - t0 < 3.0


# --- MailService.reply end to end -------------------------------------------------------------
def _raw(orig):
    return orig.as_bytes()


def test_service_reply_draft_contains_image(make):  # noqa: F811
    svc, imap = make()
    uid = imap.add("INBOX", _raw(_orig('<body><p>Hi</p><img src="cid:logo@x"></body>', inline=[("<logo@x>", PNG)])))
    svc.reply("INBOX", uid, "Yes", draft=True, uidvalidity=7)
    msg = last(imap)
    assert [c[0] for c in _carried(msg)] == ["<logo@x>"]
    assert _carried(msg)[0][3] == PNG


def test_service_skeleton_refetches_whole_message_when_small(make, monkeypatch):  # noqa: F811
    svc, imap = make()
    full = _raw(_orig('<body><img src="cid:logo@x"></body>', inline=[("<logo@x>", PNG)]))
    uid = imap.add("INBOX", full)
    skel = _raw(_orig('<body><img src="cid:logo@x"></body>'))              # same text, no image bytes
    calls = []
    monkeypatch.setattr(mail_mod.MailService, "_fetch_readable", lambda self, c, f, u, **kw: (skel, (), None, 7, True))
    monkeypatch.setattr(mail_mod.MailService, "_recall",
                        lambda self, f, uv, u: SimpleNamespace(leaves=lambda: [SimpleNamespace(ctype="image/png", decoded_size=lambda: len(PNG))]))
    real = mail_mod.MailService._fetch_raw
    monkeypatch.setattr(mail_mod.MailService, "_fetch_raw", lambda self, *a, **kw: (calls.append(1), real(self, *a, **kw))[1])
    svc.reply("INBOX", uid, "Yes", draft=True, uidvalidity=7)
    assert calls == [1] and [c[0] for c in _carried(last(imap))] == ["<logo@x>"]


def test_service_skeleton_huge_original_is_not_fetched(make, monkeypatch):  # noqa: F811
    svc, imap = make()
    uid = imap.add("INBOX", _raw(_orig('<body><img src="cid:logo@x"></body>', inline=[("<logo@x>", PNG)])))
    skel = _raw(_orig('<body><img src="cid:logo@x"></body>'))
    huge = svc.s.max_attachment_bytes * 4 + 1
    monkeypatch.setattr(mail_mod.MailService, "_fetch_readable", lambda self, c, f, u, **kw: (skel, (), None, 7, True))
    monkeypatch.setattr(mail_mod.MailService, "_recall",
                        lambda self, f, uv, u: SimpleNamespace(leaves=lambda: [SimpleNamespace(ctype="application/pdf", decoded_size=lambda: huge)]))
    monkeypatch.setattr(mail_mod.MailService, "_fetch_raw", lambda self, *a, **kw: pytest.fail("whole message must not be fetched"))
    svc.reply("INBOX", uid, "Yes", draft=True, uidvalidity=7)
    msg = last(imap)
    assert _carried(msg) == [] and "cid:" not in msg.get_body(("html",)).get_content()


# --- fix round 1 ------------------------------------------------------------------------------
def test_service_no_html_part_means_no_whole_fetch(make, monkeypatch):  # noqa: F811
    svc, imap = make(MAIL_AUTO_HTML="false")
    uid = imap.add("INBOX", _raw(_orig('<body><img src="cid:logo@x"></body>', inline=[("<logo@x>", PNG)])))
    skel = _raw(_orig('<body><img src="cid:logo@x"></body>'))
    monkeypatch.setattr(mail_mod.MailService, "_fetch_readable", lambda self, c, f, u, **kw: (skel, (), None, 7, True))
    monkeypatch.setattr(mail_mod.MailService, "_recall",
                        lambda self, f, uv, u: SimpleNamespace(leaves=lambda: [SimpleNamespace(ctype="image/png", decoded_size=lambda: 10)]))
    monkeypatch.setattr(mail_mod.MailService, "_fetch_raw", lambda self, *a, **kw: pytest.fail("must not fetch"))
    svc.reply("INBOX", uid, "Yes", draft=True, uidvalidity=7)
    assert last(imap).get_content_type() == "text/plain"


def test_cid_inside_attached_message_not_carried():
    inner = _orig('<body><img src="cid:spoof@x"></body>', inline=[("<spoof@x>", PNG)])
    o = _orig('<body><img src="cid:spoof@x"></body>')
    o.add_attachment(inner)
    r = _reply(o)
    assert _carried(r) == [] and "cid:" not in _html(r)


def test_non_image_part_not_carried():
    o = _orig('<body><img src="cid:doc@x"></body>')
    o.get_body(("html",)).add_related(b"%PDF-1", "application", "pdf", cid="<doc@x>", disposition="inline")
    r = _reply(o)
    assert _carried(r) == [] and "cid:" not in _html(r)


def test_content_id_without_brackets_is_written_with_brackets():
    r = _reply(_orig('<body><img src="cid:bare@x"></body>', inline=[("bare@x", PNG)]))
    assert [c[0] for c in _carried(r)] == ["<bare@x>"]


def test_body_inner_html_linear_and_equivalent():
    import re
    import time
    from icloud_mcp.mail import _body_inner_html
    t0 = time.monotonic()
    _body_inner_html("<body " * 170000)
    assert time.monotonic() - t0 < 1.0
    for h in ['<html><BODY class="a"><p>x</p></BODY></html>', "<p>none</p>", "<body><p>a</p></body><body>b</body>",
              "<body>no end", "</body><body>x", "<body\n>x\n</body>\n", "<body></body>", "<bodyx>y</body>"]:
        m = re.search(r"<body[^>]*>(.*)</body>", h, re.S | re.I)
        assert _body_inner_html(h) == (m.group(1) if m else h), h


def test_body_inner_html_survives_length_changing_lowercase():
    from icloud_mcp.mail import _body_inner_html
    assert _body_inner_html("<head><title>İstanbul</title></head><body><p>Merhaba</p></body>") == "<p>Merhaba</p>"
    assert _body_inner_html("<BODY><p>İİ Merhaba</p></BODY>") == "<p>İİ Merhaba</p>"
