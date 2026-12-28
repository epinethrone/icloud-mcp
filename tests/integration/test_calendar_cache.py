"""Events kept between reads: the answer must always be the one a server with no cache gives."""
import dataclasses
import random
from datetime import date, datetime, timedelta, timezone

import pytest

from icloud_mcp import cal as cal_mod
from icloud_mcp.cal import CalendarService
from test_local_stack import _up, settings  # noqa: F401 - the fixture

pytestmark = pytest.mark.skipif(not _up(5232), reason="local stack not running (dev/start_local_stack.sh)")


@pytest.fixture
def two(settings, monkeypatch):  # noqa: F811
    """(service with the cache, service without, REPORT counter of the first, a calendar of its own)"""
    cached, plain = CalendarService(settings), CalendarService(dataclasses.replace(settings, caldav_cache_seconds=0))
    name = f"cache-{random.randrange(10**9)}"
    plain.create_calendar(name)
    reports = []
    inner = cal_mod._EventCache.put
    monkeypatch.setattr(cal_mod._EventCache, "put", lambda self, *a: reports.append(a[0]) or inner(self, *a))
    yield cached, plain, reports, name
    with plain._principal() as p:
        next(c for c in plain._calendars(p) if plain._cal_name(c) == name).delete()


def events(svc, name, start, end):
    return [(e["uid"], e["start"], e["end"], e["summary"]) for e in svc.list_events(start, end, calendar=name)["events"]]


def test_unchanged_is_not_read_again_and_any_change_is_seen_at_once(two):
    cached, plain, reports, name = two
    first = plain.create_event(summary="One", start="2027-03-02T10:00:00", end="2027-03-02T11:00:00", calendar=name)["uid"]
    look = lambda svc: events(svc, name, "2027-03-01", "2027-03-08")   # noqa: E731
    assert [e[3] for e in look(cached)] == ["One"] and len(reports) == 1
    assert look(cached) == look(plain) and len(reports) == 1                      # kept
    plain.create_event(summary="Two", start="2027-03-03T10:00:00", end="2027-03-03T11:00:00", calendar=name)     # another client
    assert [e[3] for e in look(cached)] == ["One", "Two"] and len(reports) == 2
    plain.update_event(first, summary="Uno")
    assert [e[3] for e in look(cached)] == ["Uno", "Two"]
    cached.delete_event(first, confirm_token=cached.delete_event(first)["confirm_token"])                                                     # our own write
    assert [e[3] for e in look(cached)] == ["Two"]
    cached.create_event(summary="Three", start="2027-03-04T10:00:00", end="2027-03-04T11:00:00", calendar=name)
    assert look(cached) == look(plain) and len(look(cached)) == 2


def test_a_range_not_kept_costs_no_extra_question_and_later_changes_are_still_seen(two, monkeypatch):
    cached, plain, reports, name = two
    asked = []
    inner = CalendarService._current_tags
    monkeypatch.setattr(CalendarService, "_current_tags", lambda self, *a: asked.append(1) or inner(self, *a))
    march, june = ("2027-03-01", "2027-03-08"), ("2027-06-01", "2027-06-08")
    events(cached, name, *march)
    plain.create_event(summary="New", start="2027-06-02T10:00:00", end="2027-06-02T11:00:00", calendar=name)      # another client
    assert [e[3] for e in events(cached, name, *june)] == ["New"] and not asked   # kept under the tag from before that change
    plain.create_event(summary="Newer", start="2027-06-03T10:00:00", end="2027-06-03T11:00:00", calendar=name)
    assert [e[3] for e in events(cached, name, *june)] == ["New", "Newer"] and len(asked) == 1
    n = len(reports)
    assert events(cached, name, *june) == events(plain, name, *june) and len(reports) == n and len(asked) == 2


def test_random_ranges_match_a_service_without_a_cache(two):
    cached, plain, reports, name = two
    rnd = random.Random(7)
    for i in range(12):
        d = date(2027, 3, 1) + timedelta(days=rnd.randrange(40))
        if i % 3 == 0:
            plain.create_event(summary=f"day {i}", start=d.isoformat(), end=(d + timedelta(days=rnd.choice((1, 3)))).isoformat(), calendar=name)
        else:
            t = datetime(d.year, d.month, d.day, rnd.randrange(24))
            plain.create_event(summary=f"ev {i}", start=t.isoformat(), end=(t + timedelta(hours=rnd.choice((1, 30)))).isoformat(), calendar=name,
                               timezone_name=rnd.choice(("Europe/Amsterdam", "America/Los_Angeles", "Pacific/Auckland")),
                               **({"rrule": "FREQ=WEEKLY;COUNT=5"} if i % 4 == 0 else {}))
    before = 0
    for _ in range(60):
        a = datetime(2027, 3, 1, tzinfo=timezone.utc) + timedelta(hours=rnd.randrange(24 * 45))
        b = a + timedelta(hours=rnd.choice((1, 6, 24, 24 * 7, 24 * 30)))
        assert events(cached, name, a.isoformat(), b.isoformat()) == events(plain, name, a.isoformat(), b.isoformat()), (a, b)
        before += 1
    assert len(reports) < before                                                   # some were answered from what was kept


def test_a_server_without_change_tags_is_never_cached(two, monkeypatch):
    cached, plain, reports, name = two
    monkeypatch.setattr(CalendarService, "_keep_tags", lambda self, resp: {})
    events(cached, name, "2027-03-01", "2027-03-08")
    events(cached, name, "2027-03-01", "2027-03-08")
    assert not cached._events._kept


def test_kept_events_expire_and_stay_within_the_size_limit(monkeypatch):
    monkeypatch.setattr(cal_mod, "_READS_MAX_CHARS", 100)
    c, a, b = cal_mod._EventCache(10), datetime(2027, 1, 1, tzinfo=timezone.utc), datetime(2027, 2, 1, tzinfo=timezone.utc)
    c.put("/x", "t", a, b, ["a" * 60], 0)
    c.put("/y", "t", a, b, ["b" * 60], 0)
    assert list(c._kept) == ["/y"]
    c.put("/z", "t", a, b, ["c" * 101], 0)
    assert list(c._kept) == ["/y"]
    c.wrote(())
    c.put("/x", "t", a, b, ["late"], 0)                                           # read before our own write: not kept
    assert not c._kept
    c.put("/x", "t", a, b, ["a"], c.gen)
    c.expire(cal_mod.time.monotonic() + 11)
    assert not c._kept
