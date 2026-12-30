"""Light Markdown -> email HTML for bodies written as plain text.

With MAIL_AUTO_HTML=true, when a caller sends no body_html, the server builds one from the
plain-text body so mail clients (Spark, Apple Mail) show real paragraphs, lists, bold and links. Escapes all text;
only the tags below are ever produced: div, br, ul, ol, li, b, i, a.
"""
from __future__ import annotations

import html
import re
from urllib.parse import urlsplit

_BULLET = re.compile(r"^ {0,3}[-*•] ++(.*\S.*)$")
_NUMBER = re.compile(r"^ {0,3}(\d{1,3})[.)] ++(.*\S.*)$")
_LINK = re.compile(r"\[([^\[\]\n]{1,300})\]\((https?://[^\s()]{1,2000})\)")
_URLISH_LABEL = re.compile(r"(?:https?://\S+|(?:[\w-]{1,63}\.){1,5}[a-zA-Z]{2,24}(?:[/:?#]\S*)?)\Z", re.I)
_URL = re.compile(r"https?://[^\s<>\"'*]*[^\s<>\"'*.,;:!?)\]]")
_BOLD = re.compile(r"\*\*(?=[^\s*])([^*\n]*?[^\s*])\*\*")
_WRAPPED_URL = re.compile(r"\*{1,2}(https?://[^\s<>\"'*]+)\*{1,2}")
_ITALIC = re.compile(r"(?<![*\w])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?![*\w])")


def _emph(escaped: str) -> str:
    return _ITALIC.sub(r"<i>\1</i>", _BOLD.sub(r"<b>\1</b>", escaped))


def _anchor(url: str, label_html: str) -> str:
    return f'<a href="{html.escape(url, quote=True)}">{label_html}</a>'


def _inline_plain(s: str) -> str:
    s = _WRAPPED_URL.sub(r"\1", s)            # **https://x** -> a plain link; never put * into an href
    parts, pos = [], 0
    for m in _URL.finditer(s):
        parts.append(_emph(html.escape(s[pos:m.start()], quote=False)))
        parts.append(_anchor(m.group(0), html.escape(m.group(0), quote=False)))
        pos = m.end()
    parts.append(_emph(html.escape(s[pos:], quote=False)))
    return "".join(parts)


def _host(u: str) -> str:
    h = (urlsplit(u if "//" in u else "//" + u).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _spoofed_label(label: str, url: str) -> bool:
    """True when the label itself reads as a URL or bare domain whose host differs from the link's host."""
    lab = label.strip()
    if not _URLISH_LABEL.match(lab):
        return False
    return _host(lab) != _host(url)


def _inline(s: str) -> str:
    parts, pos = [], 0
    for m in _LINK.finditer(s):
        parts.append(_inline_plain(s[pos:m.start()]))
        label = m.group(1)
        if _spoofed_label(label, m.group(2)):
            label = m.group(2)                 # never show a different site's name as the visible text
        parts.append(_anchor(m.group(2), _emph(html.escape(label, quote=False))))
        pos = m.end()
    parts.append(_inline_plain(s[pos:]))
    return "".join(parts)


def render_body_html(text: str) -> str:
    """Plain text with light Markdown -> HTML fragment in Apple Mail's own shape (a <div> per line, <div><br></div>
    per blank line). '- ', '* ' and '• ' lines become <ul>, '1. ' / '1) ' lines <ol>; **bold**, *italic*,
    [text](url) and bare http(s) URLs are rendered; everything else is escaped."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        if _BULLET.match(lines[i]):
            items = []
            while i < len(lines) and _BULLET.match(lines[i]):
                items.append(_BULLET.match(lines[i]).group(1))
                i += 1
            out.append("<ul>" + "".join(f"<li>{_inline(x)}</li>" for x in items) + "</ul>")
            continue
        m = _NUMBER.match(lines[i])
        if m:
            start = int(m.group(1))
            items = []
            while i < len(lines) and _NUMBER.match(lines[i]):
                items.append(_NUMBER.match(lines[i]).group(2))
                i += 1
            attr = "" if start == 1 else f' start="{start}"'
            out.append(f"<ol{attr}>" + "".join(f"<li>{_inline(x)}</li>" for x in items) + "</ol>")
            continue
        line = lines[i]
        out.append("<div><br></div>" if not line.strip() else f"<div>{_inline(line)}</div>")
        i += 1
    return "".join(out)


def markdown_to_plain(text: str) -> str:
    """The text/plain twin of render_body_html: drop **/* emphasis markers, write [text](url) as 'text (url)'.
    List markers and line breaks stay as written."""
    t = _LINK.sub(lambda m: f"{m.group(1)} ({m.group(2)})", text)
    return _ITALIC.sub(r"\1", _BOLD.sub(r"\1", t))


def auto_html(body: str | None, body_html: str | None, enabled: bool = True) -> tuple[str | None, str | None]:
    """(plain, html) to build a message from. Caller-supplied HTML always wins; with none, an enabled server derives
    both from the body. Empty or missing bodies and MAIL_AUTO_HTML=false leave everything as given."""
    if not enabled or body_html is not None or body is None or not body.strip():
        return body, body_html
    return markdown_to_plain(body), render_body_html(body)
