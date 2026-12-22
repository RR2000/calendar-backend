"""Events as the page and the assistant see them (JSON), from and to iCalendar.

- Reading: every occurrence in a range, recurrences expanded (recurring-ical-events: RRULE, RDATE, EXDATE, moved
  occurrences), times in the time zone of the calendar (CALENDAR_TIMEZONE), all-day events as dates with an exclusive
  end, like iCalendar.
- Writing: a new event is one VEVENT in its own file (<uid>.ics) with TZID and a VTIMEZONE; a change keeps everything
  the phone put there (alarms, attendees, X- properties) and changes only title, times, place and notes. Of a repeating
  event only title, place and notes can change here (the series stays as the phone made it).
"""
import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events

PRODID = "-//raoulrondinella.dev//calendar-backend//EN"
MAX_TITLE, MAX_LOCATION, MAX_NOTES = 200, 200, 4000
MAX_DAYS = 92
MAX_EVENT_DAYS = 366
MAX_OCCURRENCES = 2000

# Compact rules of the zones the house uses (as Apple writes them); any other zone is written in UTC
VTIMEZONES = {
    "Europe/Rome": """BEGIN:VTIMEZONE
TZID:Europe/Rome
BEGIN:DAYLIGHT
TZOFFSETFROM:+0100
TZOFFSETTO:+0200
TZNAME:CEST
DTSTART:19810329T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU
END:DAYLIGHT
BEGIN:STANDARD
TZOFFSETFROM:+0200
TZOFFSETTO:+0100
TZNAME:CET
DTSTART:19961027T030000
RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU
END:STANDARD
END:VTIMEZONE
""",
}


class Invalid(Exception):
    def __init__(self, field, message):
        super().__init__(message)
        self.field, self.message = field, message


# --- input ------------------------------------------------------------------------------------------------------------
def parse_day(value, field):
    s = str(value or "")
    try:
        if len(s) != 10:
            raise ValueError()
        return date.fromisoformat(s)
    except ValueError:
        raise Invalid(field, "a date YYYY-MM-DD")


def parse_moment(value, field, tz):
    """'2026-12-23T20:00' (time of the calendar's zone) or with an offset/Z -> aware datetime in tz."""
    s = str(value or "")
    if len(s) < 16 or s[10] != "T":
        raise Invalid(field, "a date and time YYYY-MM-DDTHH:MM")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise Invalid(field, "a date and time YYYY-MM-DDTHH:MM")
    dt = dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)
    return dt.replace(microsecond=0)


def parse_range(args, tz):
    """from/to of a GET: local dates (to exclusive) or date-times; at most MAX_DAYS. -> (start, end) aware."""
    def one(name):
        v = args.get(name) or ""
        if len(v) == 10:
            return datetime.combine(parse_day(v, name), time(0), tz)
        return parse_moment(v, name, tz)
    start, end = one("from"), one("to")
    if end <= start or end - start > timedelta(days=MAX_DAYS):
        raise Invalid("range", f"from before to, at most {MAX_DAYS} days")
    return start, end


def text(body, key, limit, required=False):
    v = body.get(key, "")
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise Invalid(key, "text")
    v = v.replace("\r\n", "\n").strip()
    if any(ord(c) < 32 and c not in "\n\t" for c in v):
        raise Invalid(key, "control characters are not allowed")
    if key != "notes":
        v = " ".join(v.split())
    if required and not v:
        raise Invalid(key, "required")
    if len(v) > limit:
        raise Invalid(key, f"at most {limit} characters")
    return v


def parse_fields(body, tz):
    """The fields of a new or changed event: title, all_day, start, end (aware datetimes or dates, end exclusive),
    location, notes."""
    if not isinstance(body, dict):
        raise Invalid("body", "a JSON object")
    title = text(body, "title", MAX_TITLE, required=True)
    location = text(body, "location", MAX_LOCATION)
    notes = text(body, "notes", MAX_NOTES)
    all_day = body.get("allDay") is True
    if all_day:
        start = parse_day(body.get("start"), "start")
        end = parse_day(body["end"], "end") if body.get("end") else start + timedelta(days=1)
    else:
        start = parse_moment(body.get("start"), "start", tz)
        end = parse_moment(body["end"], "end", tz) if body.get("end") else start + timedelta(hours=1)
    if end <= start:
        raise Invalid("end", "after the start")
    if end - start > timedelta(days=MAX_EVENT_DAYS):
        raise Invalid("end", f"at most {MAX_EVENT_DAYS} days after the start")
    return {"title": title, "all_day": all_day, "start": start, "end": end, "location": location, "notes": notes}


# --- output -----------------------------------------------------------------------------------------------------------
def _local(v, tz):
    if isinstance(v, datetime):
        return (v.replace(tzinfo=tz) if v.tzinfo is None else v.astimezone(tz)).replace(microsecond=0)
    return v


def _iso(v):
    return v.isoformat(timespec="seconds") if isinstance(v, datetime) else v.isoformat()


def occurrences(cid, name, etag, ics, start, end, tz):
    """The occurrences in [start, end) of one item as JSON events."""
    try:
        cal = icalendar.Calendar.from_ical(ics)
    except ValueError:
        return []
    masters = [e for e in cal.walk("VEVENT") if "RECURRENCE-ID" not in e]
    recurring = any(("RRULE" in e or "RDATE" in e) for e in masters) or any(
        "RECURRENCE-ID" in e for e in cal.walk("VEVENT"))
    try:
        found = recurring_ical_events.of(cal).between(start, end)
    except Exception:  # noqa: BLE001 - a broken rule of somebody else's client must not hide the other events
        return []
    out = []
    for ev in found[:MAX_OCCURRENCES]:
        s = _local(ev.get("DTSTART").dt, tz)
        e = _local(ev.end, tz) if ("DTEND" in ev or "DURATION" in ev) else None
        all_day = not isinstance(s, datetime)
        if e is None:
            e = s + (timedelta(days=1) if all_day else timedelta(0))
        rid = ev.get("RECURRENCE-ID")
        out.append({
            "id": f"{cid}/{name}", "calendar": cid, "href": name, "uid": str(ev.get("UID", "")),
            "title": str(ev.get("SUMMARY", "")).strip(), "start": _iso(s), "end": _iso(e), "allDay": all_day,
            "location": str(ev.get("LOCATION", "")).strip(), "notes": str(ev.get("DESCRIPTION", "")).strip(),
            "recurring": recurring, "recurrenceId": _iso(_local(rid.dt, tz)) if (recurring and rid is not None) else None,
            "etag": etag,
        })
    return out


def sort_key(e):
    # all-day first on a day, then by start
    return (e["start"][:10], not e["allDay"], e["start"], e["title"].lower())


# --- writing ----------------------------------------------------------------------------------------------------------
def _set_times(ev, f, tzname):
    for k in ("DTSTART", "DTEND", "DURATION"):
        ev.pop(k, None)
    if f["all_day"]:
        ev.add("dtstart", f["start"])
        ev.add("dtend", f["end"])
        return
    s, e = f["start"], f["end"]
    if tzname not in VTIMEZONES:
        s, e = s.astimezone(timezone.utc), e.astimezone(timezone.utc)
    ev.add("dtstart", s)
    ev.add("dtend", e)


def _set_text(ev, f):
    for key, prop in (("title", "SUMMARY"), ("location", "LOCATION"), ("notes", "DESCRIPTION")):
        ev.pop(prop, None)
        if f[key]:
            ev.add(prop.lower(), f[key])


def _stamp(ev):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    for k in ("DTSTAMP", "LAST-MODIFIED"):
        ev.pop(k, None)
    ev.add("dtstamp", now)
    ev.add("last-modified", now)


def _with_timezone(cal, tzname):
    if tzname in VTIMEZONES and not any(str(t.get("TZID")) == tzname for t in cal.walk("VTIMEZONE")):
        cal.subcomponents.insert(0, icalendar.Timezone.from_ical(VTIMEZONES[tzname]))


def new_item(f, tzname):
    """(file name, iCalendar text) of a new event."""
    uid = f"{uuid.uuid4()}"
    cal = icalendar.Calendar()
    cal.add("prodid", PRODID)
    cal.add("version", "2.0")
    ev = icalendar.Event()
    ev.add("uid", uid)
    _stamp(ev)
    ev.add("created", ev["DTSTAMP"].dt)
    _set_text(ev, f)
    _set_times(ev, f, tzname)
    ev.add("sequence", 0)
    cal.add_component(ev)
    if not f["all_day"]:
        _with_timezone(cal, tzname)
    return f"{uid}.ics", cal.to_ical().decode()


def changed_item(ics, f, tzname):
    """The item with the new fields. Returns (iCalendar text, recurring). A repeating event keeps its times."""
    cal = icalendar.Calendar.from_ical(ics)
    events = list(cal.walk("VEVENT"))
    masters = [e for e in events if "RECURRENCE-ID" not in e]
    if len(masters) != 1:
        raise Invalid("event", "this item cannot be changed here (more than one event in it): use the phone")
    ev = masters[0]
    recurring = "RRULE" in ev or "RDATE" in ev or len(events) > 1
    _set_text(ev, f)
    if not recurring:
        _set_times(ev, f, tzname)
        if not f["all_day"]:
            _with_timezone(cal, tzname)
    seq = ev.get("SEQUENCE")
    ev.pop("SEQUENCE", None)
    ev.add("sequence", (int(seq) if seq is not None else 0) + 1)
    _stamp(ev)
    return cal.to_ical().decode(), recurring


def zone(name):
    return ZoneInfo(name)
