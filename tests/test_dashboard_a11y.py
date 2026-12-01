"""What screen readers get from the dashboard: names for the table and its columns, counts said in words, decoration kept
quiet, and a request chosen from the list landing on that request."""
import re

from test_dashboard import client, queue, signed_in, web  # noqa: F401  (web is a fixture)


async def test_the_overview_table_has_a_caption_scopes_and_row_headers(web):
    app, mcp, _, _ = web()
    queue(mcp)
    async with client(app) as c:
        await signed_in(c)
        page = (await c.get("/dashboard")).text
    table = re.search(r'<table class="waits">.*?</table>', page, re.S)[0]
    assert '<caption class="sr-only">Requests waiting for your approval</caption>' in table
    assert "<th></th>" not in table and '<span class="sr-only">Actions</span>' in table
    assert table.count('<th scope="col">') == 4 and '<th scope="row"><details>' in table


async def test_the_waiting_count_is_said_in_words_and_the_number_and_bar_are_hidden(web):
    app, mcp, _, _ = web()
    queue(mcp)
    async with client(app) as c:
        await signed_in(c)
        page = (await c.get("/dashboard")).text
    assert 'aria-label="1 waiting"' not in page                   # aria-label on a plain span is not reliably read
    assert '<span class="count" aria-hidden="true">1</span>' in page and '<span class="num" aria-hidden="true">1</span>' in page
    assert page.count('<span class="sr-only waiting">, 1 waiting</span>') == 2
    assert 'class="track" aria-hidden="true"' in page and 'role="img"' not in page


async def test_choosing_a_request_lands_on_it(web):
    app, mcp, _, _ = web()
    oid = queue(mcp)
    async with client(app) as c:
        await signed_in(c)
        listed = (await c.get("/dashboard/approvals")).text
        assert f'href="/dashboard/approvals?item=mail:{oid}#request"' in listed
        assert '<h2 id="request" tabindex="-1">' in listed
        gone = (await c.get("/dashboard/approvals?item=mail:nope")).text
        assert '<h2 id="request" tabindex="-1">No longer waiting</h2>' in gone


def test_the_disclosure_arrows_are_not_read_out():
    from icloud_mcp.dashboard import _CSS
    assert 'content:"▸"/""' in _CSS and 'content:"▾"/""' in _CSS
    assert ".sr-only{" in _CSS
