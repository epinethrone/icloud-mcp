from icloud_mcp.mdhtml import auto_html, markdown_to_plain, render_body_html


def test_paragraphs_and_blank_lines_follow_apple_mail_shape():
    assert render_body_html("Hi Anna,\n\nThanks.\nWayan") == (
        "<div>Hi Anna,</div><div><br></div><div>Thanks.</div><div>Wayan</div>"
    )


def test_crlf_is_normalised():
    assert render_body_html("a\r\nb") == "<div>a</div><div>b</div>"


def test_text_is_escaped():
    out = render_body_html("1 < 2 & <script>alert(1)</script>")
    assert "<script>" not in out
    assert out == "<div>1 &lt; 2 &amp; &lt;script&gt;alert(1)&lt;/script&gt;</div>"


def test_bullets_become_one_list():
    assert render_body_html("Next steps:\n- Send CV\n* Book call\n• Pay") == (
        "<div>Next steps:</div><ul><li>Send CV</li><li>Book call</li><li>Pay</li></ul>"
    )


def test_numbered_list_and_start():
    assert render_body_html("1. one\n2) two") == "<ol><li>one</li><li>two</li></ol>"
    assert render_body_html("3. three\n4. four") == '<ol start="3"><li>three</li><li>four</li></ol>'


def test_signature_separator_is_not_a_bullet():
    assert render_body_html("-- \nWayan") == "<div>-- </div><div>Wayan</div>"


def test_bold_italic():
    assert render_body_html("**Confirm** by *Friday*") == "<div><b>Confirm</b> by <i>Friday</i></div>"


def test_arithmetic_star_is_not_italic():
    assert render_body_html("2 * 3 * 4") == "<div>2 * 3 * 4</div>"


def test_markdown_link_and_bare_url():
    out = render_body_html("See [the deck](https://ex.com/a?b=1&c=2) or https://ex.org/x.")
    assert out == (
        '<div>See <a href="https://ex.com/a?b=1&amp;c=2">the deck</a> or '
        '<a href="https://ex.org/x">https://ex.org/x</a>.</div>'
    )


def test_javascript_link_is_not_linked():
    out = render_body_html("[x](javascript:alert(1))")
    assert "<a " not in out


def test_markdown_to_plain():
    assert markdown_to_plain("**Confirm** by *Friday*: [deck](https://ex.com)\n- item") == (
        "Confirm by Friday: deck (https://ex.com)\n- item"
    )


def test_auto_html_builds_both_when_no_html_given():
    plain, htm = auto_html("**Hi**", None)
    assert plain == "Hi"
    assert htm == "<div><b>Hi</b></div>"


def test_auto_html_keeps_caller_html():
    assert auto_html("**Hi**", "<table></table>") == ("**Hi**", "<table></table>")


def test_auto_html_disabled_or_empty_is_untouched():
    assert auto_html("**Hi**", None, enabled=False) == ("**Hi**", None)
    assert auto_html("", None) == ("", None)
    assert auto_html(None, None) == (None, None)
    assert auto_html("  \n", None) == ("  \n", None)


def test_emphasis_around_a_bare_url_is_dropped_not_linked():
    assert render_body_html("see **https://x.com/a** now") == (
        '<div>see <a href="https://x.com/a">https://x.com/a</a> now</div>'
    )


def test_bold_does_not_span_a_star():
    assert render_body_html("**a *b* c**") == "<div>**a <i>b</i> c**</div>"


def test_pathological_input_is_fast():
    import time
    for text in ("**a " * 20000, "[" * 40000, "*a " * 20000, "https://" * 5000):
        t0 = time.monotonic()
        render_body_html(text)
        markdown_to_plain(text)
        assert time.monotonic() - t0 < 1.0, text[:12]


def test_whitespace_after_list_marker_is_fast():
    import time
    for text in ("- " + " " * 50000, "1. " + " " * 50000):
        t0 = time.monotonic()
        render_body_html(text)
        markdown_to_plain(text)
        assert time.monotonic() - t0 < 1.0, text[:4]


def test_link_label_that_names_another_site_shows_the_real_url():
    out = render_body_html("[https://paypal.com/login](https://evil.example/x)")
    assert '<a href="https://evil.example/x">https://evil.example/x</a>' in out
    assert "paypal" not in out
    assert "paypal" not in render_body_html("[paypal.com](https://evil.example/x)")
    # same host (or an ordinary label) is kept
    assert ">https://example.org/a<" in render_body_html("[https://example.org/a](https://www.example.org/b)")
    assert ">the report<" in render_body_html("[the report](https://evil.example/x)")
