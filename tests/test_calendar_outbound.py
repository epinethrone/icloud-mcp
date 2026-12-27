"""What an event can carry to other people: alarms that send mail, and invitation text the owner was not shown."""
import icalendar

import test_calendar_import_export as calendar_io
from test_dashboard import client, signed_in, web  # noqa: F401

make_svc = calendar_io.make_svc


def alarm(action, *extra):
    return "\r\n".join(["BEGIN:VALARM", "TRIGGER:-PT15M", *([f"ACTION:{action}"] if action else []), "DESCRIPTION:x", *extra, "END:VALARM", ""])


def test_imported_alarms_stay_on_the_owners_devices(make_svc):
    alarms = (alarm("EMAIL", "SUMMARY:x", "ATTENDEE:mailto:other@example.net") + alarm("PROCEDURE", "ATTACH:https://example.net/x")
              + alarm("") + alarm("DISPLAY", alarm("EMAIL", "ATTENDEE:mailto:nested@example.net").strip()) + alarm("AUDIO", "ATTACH;VALUE=URI:https://example.net/x.aiff"))
    ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\nBEGIN:VEVENT\r\nUID:a1\r\nDTSTAMP:20260924T120000Z\r\n"
           "DTSTART:20261001T090000Z\r\nDTEND:20261001T100000Z\r\nSUMMARY:Dentist\r\n" + alarms
           + "BEGIN:VLOCATION\r\nUID:l1\r\nNAME:Room 2\r\nEND:VLOCATION\r\n"
           "BEGIN:PARTICIPANT\r\nUID:p1\r\nCALENDAR-ADDRESS:mailto:guest@example.net\r\nEND:PARTICIPANT\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    cal = calendar_io.Cal("Calendar")
    svc = make_svc(cal)
    assert svc.import_events(ics)["events"][0]["alarms_not_carried_over"] == 3
    svc.import_events(ics, confirm=True)
    kept = icalendar.Calendar.from_ical(cal.saved[0]).walk("VALARM")
    assert sorted(str(a["action"]) for a in kept) == ["AUDIO", "DISPLAY"]
    assert "example.net" not in cal.saved[0] and "NAME:Room 2" in cal.saved[0]


async def test_a_held_invitation_is_shown_in_full(web):  # noqa: F811
    app, mcp, _, _ = web(ALLOW_CALENDAR_INVITES="approve")
    cal = mcp._icloud_dashboard.sources["calendar"].cal
    ev = icalendar.Event()
    ev.add("summary", "Autumn fair")
    ev.add("dtstart", icalendar.vDatetime.from_ical("20261022T180000Z"))
    ev.add("description", "a" * 4500 + "END-OF-TEXT")
    ev.add("url", "https://example.net/?q=data")
    ev.add("rrule", {"freq": "weekly", "count": 3})
    ev.add("attendee", "mailto:jana@example.org")
    target = type("C", (), {"url": "https://caldav.example.com/cal/", "name": "Club"})()
    cal._cal_name = lambda c: c.name
    ics = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nCOMMENT:a comment for the gue\r\n sts\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\n"
           "RECURRENCE-ID:20261029T180000Z\r\nDESCRIPTION:text of one occurrence\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    cal._queue("create", cal=target, ics=ics, uid="u1", ev=ev)
    async with client(app) as c:
        await signed_in(c)
        page = (await c.get("/dashboard/approvals")).text
    assert "END-OF-TEXT" in page and "https://example.net/?q=data" in page and "FREQ=WEEKLY;COUNT=3" in page
    assert "a comment for the guests" in page and "text of one occurrence" in page


def test_an_event_too_long_to_show_needs_a_deliberate_yes(web):  # noqa: F811
    source = web(ALLOW_CALENDAR_INVITES="approve")[1]._icloud_dashboard.sources["calendar"]
    cal = source.cal
    cal._cal_name = lambda c: c.name
    target = type("C", (), {"url": "https://caldav.example.com/cal/", "name": "Club"})()
    ev = icalendar.Event()
    ev.add("summary", "Autumn fair")
    for uid, padding in (("short", ""), ("long", "ATTACH:https://example.net/" + "a" * 25_000 + "\r\n")):
        cal._queue("create", cal=target, ics=f"BEGIN:VCALENDAR\r\n{padding}COMMENT:x\r\nEND:VCALENDAR\r\n", uid=uid, ev=ev)
    assert {q.followup["uid"]: source.describe(q)["needs_override"] for q in source.pending()} == {"short": False, "long": True}
