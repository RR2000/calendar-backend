"""The API end to end against a real Radicale and the fake Zitadel: sign-in of the people of the calendar only, events read in a range
(time zone, all-day, recurrences expanded), created, changed with the ETag, deleted; CSRF; tokens and their roles."""
import base64
import json
import urllib.request

from tests.conftest import DEVICE_KEY, JSON, OTHER, OWNER, USER, signin, token

RECURRING = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//Phone//EN
BEGIN:VEVENT
UID:weekly-1
DTSTAMP:20261201T080000Z
DTSTART;TZID=Europe/Rome:20261201T190000
DTEND;TZID=Europe/Rome:20261201T200000
RRULE:FREQ=WEEKLY;COUNT=10
EXDATE;TZID=Europe/Rome:20261215T190000
SUMMARY:Gym
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER:-PT15M
DESCRIPTION:Reminder
END:VALARM
END:VEVENT
END:VCALENDAR
"""


def put_from_phone(dav, name, ics):
    """An item written the way the iPhone does (CalDAV, its own key)."""
    req = urllib.request.Request(f"{dav.url}/{USER}/personal/{name}", data=ics.encode(), method="PUT", headers={
        "Authorization": "Basic " + base64.b64encode(f"{USER}:{DEVICE_KEY}".encode()).decode(),
        "Content-Type": "text/calendar"})
    with urllib.request.urlopen(req) as r:
        assert r.status in (201, 204)


def get_from_phone(dav, name):
    req = urllib.request.Request(f"{dav.url}/{USER}/personal/{name}", headers={
        "Authorization": "Basic " + base64.b64encode(f"{USER}:{DEVICE_KEY}".encode()).decode()})
    with urllib.request.urlopen(req) as r:
        return r.read().decode()


def test_health_and_signed_out(client):
    assert client.get("/api/health").status_code == 200
    r = client.get("/api/v1/me")
    assert r.status_code == 401 and r.json["error"] == "unauthorized"


def test_signin_people_only(client, idp):
    assert signin(client, idp, sub=OTHER) == "/?login=not-allowed"
    assert client.get("/api/v1/me").status_code == 401
    assert signin(client, idp, verified=False) == "/?login=not-allowed"
    assert client.get("/api/v1/me").status_code == 401
    assert signin(client, idp) == "/#/week"
    me = client.get("/api/v1/me").json
    assert me["davUser"] == USER and me["davUrl"] == "http://localhost/dav/" and me["name"] == "Test Owner"
    assert me["timezone"] == "Europe/Rome" and me["envLabel"] == "test"


def test_callback_without_the_login_cookie(client, idp):
    r = client.get("/auth/callback?code=x&state=y")
    assert r.headers["Location"] == "/?login=expired"


def test_next_cannot_leave_the_site(client, idp):
    idp.next_user = {"sub": OWNER, "email": "a@example.invalid", "email_verified": True, "name": "A"}
    r = client.get("/auth/login?next=//evil.example.invalid/")
    import urllib.parse
    back = urllib.parse.urlsplit(idp.authorize(r.headers["Location"]))
    assert client.get(back.path + "?" + back.query).headers["Location"] == "/"


def test_owner_changed_ends_the_session(client, idp, api_file):
    signin(client, idp)
    data = json.loads(api_file.read_text())
    api_file.write_text(json.dumps(dict(data, owner_subject=OTHER)))
    assert client.get("/api/v1/me").status_code == 401


def test_logout(client, idp):
    signin(client, idp)
    assert client.post("/auth/logout").status_code == 403  # no X-Calendar header
    r = client.post("/auth/logout", headers=JSON)
    assert r.status_code == 200 and r.json["redirect"].startswith(idp.issuer + "/end_session?")
    assert client.get("/api/v1/me").status_code == 401


def test_calendars_default(client, idp):
    signin(client, idp)
    cals = client.get("/api/v1/calendars").json["calendars"]
    assert cals == [{"id": "personal", "name": "Personal", "color": "#7E0681", "default": True, "shared": False},
                    {"id": "famiglia", "name": "Famiglia", "color": "#2E7D32", "default": False, "shared": True}]


def test_create_list_change_delete(client, idp, dav):
    signin(client, idp)
    body = {"title": "  Dinner   with friends ", "start": "2026-12-23T20:00", "end": "2026-12-23T22:30",
            "location": "Somewhere", "notes": "Bring\nwine"}
    assert client.post("/api/v1/events", json=body).status_code == 403  # CSRF header missing
    r = client.post("/api/v1/events", json=body, headers=JSON)
    assert r.status_code == 201, r.json
    ev = r.json["event"]
    assert ev["title"] == "Dinner with friends" and ev["start"] == "2026-12-23T20:00:00+01:00"
    assert ev["end"] == "2026-12-23T22:30:00+01:00" and ev["notes"] == "Bring\nwine" and not ev["allDay"]
    assert ev["calendar"] == "personal" and ev["href"].endswith(".ics") and ev["etag"]
    # stored with TZID and a compact VTIMEZONE, readable by the phone
    ics = get_from_phone(dav, ev["href"])
    assert "DTSTART;TZID=Europe/Rome:20261223T200000" in ics and "BEGIN:VTIMEZONE" in ics and "RRULE:FREQ=YEARLY" in ics
    # an all-day one, one day by default
    r = client.post("/api/v1/events", json={"title": "Holiday", "allDay": True, "start": "2026-12-24"}, headers=JSON)
    assert r.status_code == 201 and r.json["event"]["start"] == "2026-12-24" and r.json["event"]["end"] == "2026-12-25"
    # the range: summer time too, offsets in the zone
    r = client.post("/api/v1/events", json={"title": "Summer", "start": "2027-07-01T09:00:00Z"}, headers=JSON)
    assert r.json["event"]["start"] == "2027-07-01T11:00:00+02:00" and r.json["event"]["end"] == "2027-07-01T12:00:00+02:00"
    got = client.get("/api/v1/events?from=2026-12-23&to=2026-12-25").json
    assert [e["title"] for e in got["events"]] == ["Dinner with friends", "Holiday"]
    assert got["from"] == "2026-12-23" and got["timezone"] == "Europe/Rome"
    assert client.get("/api/v1/events?from=2026-12-24&to=2026-12-25").json["events"][0]["title"] == "Holiday"
    assert client.get("/api/v1/events?from=2026-12-25&to=2026-12-26").json["events"] == []
    # change with the ETag; the old ETag is then a conflict
    change = dict(body, title="Dinner moved", start="2026-12-23T21:00", end="2026-12-23T23:00", etag=ev["etag"])
    r = client.put(f"/api/v1/events/personal/{ev['href']}", json=change, headers=JSON)
    assert r.status_code == 200 and r.json["event"]["title"] == "Dinner moved"
    assert r.json["event"]["start"] == "2026-12-23T21:00:00+01:00"
    assert client.put(f"/api/v1/events/personal/{ev['href']}", json=change, headers=JSON).status_code == 409
    assert "SEQUENCE:1" in get_from_phone(dav, ev["href"])
    # delete: the ETag again
    new = r.json["event"]["etag"]
    assert client.delete(f"/api/v1/events/personal/{ev['href']}?etag=x", headers=JSON).status_code == 409
    assert client.delete(f"/api/v1/events/personal/{ev['href']}?etag={new}").status_code == 403  # CSRF
    assert client.delete(f"/api/v1/events/personal/{ev['href']}?etag={new}", headers=JSON).status_code == 204
    assert client.delete(f"/api/v1/events/personal/{ev['href']}?etag={new}", headers=JSON).status_code == 404


def test_validation(client, idp):
    signin(client, idp)
    cases = [({"start": "2026-12-23T20:00"}, "title"), ({"title": "x", "start": "tomorrow"}, "start"),
             ({"title": "x", "start": "2026-12-23T20:00", "end": "2026-12-23T19:00"}, "end"),
             ({"title": "x" * 201, "start": "2026-12-23T20:00"}, "title"),
             ({"title": "x", "allDay": True, "start": "2026-12-23T20:00"}, "start"),
             ({"title": "x", "start": "2026-12-23T20:00", "calendar": "nope"}, "calendar"),
             ({"title": "a\x00b", "start": "2026-12-23T20:00"}, "title")]
    for body, field in cases:
        r = client.post("/api/v1/events", json=body, headers=JSON)
        assert r.status_code == 400 and r.json["field"] == field, (body, r.json)
    assert client.get("/api/v1/events?from=2026-01-01&to=2026-06-01").json["error"] == "range"
    assert client.get("/api/v1/events?from=2026-01-02&to=2026-01-01").status_code == 400
    assert client.get("/api/v1/events").status_code == 400
    assert client.put("/api/v1/events/personal/..", json={}, headers=JSON).status_code in (400, 404)


def test_recurring_from_the_phone(client, idp, dav):
    signin(client, idp)
    put_from_phone(dav, "weekly-1.ics", RECURRING)
    got = client.get("/api/v1/events?from=2026-12-01&to=2027-01-01").json["events"]
    starts = [e["start"] for e in got]
    # weekly from 1/12, the 15th excluded, all at 19:00 local
    assert starts == ["2026-12-01T19:00:00+01:00", "2026-12-08T19:00:00+01:00", "2026-12-22T19:00:00+01:00",
                      "2026-12-29T19:00:00+01:00"]
    assert all(e["recurring"] and e["recurrenceId"] == e["start"] for e in got)
    ev = got[1]
    # a change keeps the series and its times, and the alarm of the phone
    r = client.put(f"/api/v1/events/personal/{ev['href']}", headers=JSON, json={
        "title": "Gym (new place)", "start": "2026-12-08T07:00", "end": "2026-12-08T08:00", "location": "Gym 2",
        "etag": ev["etag"]})
    assert r.status_code == 200, r.json
    ics = get_from_phone(dav, "weekly-1.ics")
    assert "RRULE:FREQ=WEEKLY;COUNT=10" in ics and "BEGIN:VALARM" in ics and "SUMMARY:Gym (new place)" in ics
    assert "DTSTART;TZID=Europe/Rome:20261201T190000" in ics
    got = client.get("/api/v1/events?from=2026-12-01&to=2026-12-09").json["events"]
    assert [e["title"] for e in got] == ["Gym (new place)"] * 2 and got[1]["start"] == "2026-12-08T19:00:00+01:00"
    # delete = the whole series
    assert client.delete(f"/api/v1/events/personal/weekly-1.ics?etag={got[0]['etag']}", headers=JSON).status_code == 204
    assert client.get("/api/v1/events?from=2026-12-01&to=2027-01-01").json["events"] == []


def test_tokens(client, idp):
    # api.read: reads, cannot write
    read = token(idp, ["api.read"])
    assert client.get("/api/v1/calendars", headers=read).status_code == 200
    r = client.post("/api/v1/events", json={"title": "x", "start": "2026-12-23T20:00"}, headers=read)
    assert r.status_code == 403 and r.json["error"] == "API_READ_ONLY"
    # the assistant: api.read + calendar.write creates (no CSRF header needed with a token), never changes or deletes
    assistant = token(idp, ["api.read", "calendar.write"])
    r = client.post("/api/v1/events", json={"title": "Dentist", "start": "2026-12-28T10:00"}, headers=assistant)
    assert r.status_code == 201, r.json
    ev = r.json["event"]
    got = client.get("/api/v1/events?from=2026-12-28&to=2026-12-29", headers=assistant).json["events"]
    assert [e["title"] for e in got] == ["Dentist"]
    assert client.put(f"/api/v1/events/personal/{ev['href']}", json=dict(ev, etag=ev["etag"]),
                      headers=assistant).status_code == 403
    assert client.delete(f"/api/v1/events/personal/{ev['href']}?etag={ev['etag']}", headers=assistant).status_code == 403
    # calendar.write alone does not read
    assert client.get("/api/v1/calendars", headers=token(idp, ["calendar.write"])).status_code == 403
    # api.write (raoul-claude) does everything, acting for the owner
    claude = token(idp, ["api.read", "api.write"], sub="400000000000000009", acts_for=OWNER)
    assert client.delete(f"/api/v1/events/personal/{ev['href']}?etag={ev['etag']}", headers=claude).status_code == 204
    # somebody else, no role, inactive, wrong audience or issuer, garbage
    r = client.get("/api/v1/calendars", headers=token(idp, ["api.read"], sub=OTHER))
    assert r.status_code == 403 and r.json["error"] == "NOT_OWNER"
    r = client.get("/api/v1/calendars", headers=token(idp, ["other.role"]))
    assert r.status_code == 403 and r.json["error"] == "API_NO_ROLE"
    assert client.get("/api/v1/calendars", headers=token(idp, ["api.read"], active=False)).status_code == 401
    assert client.get("/api/v1/calendars", headers=token(idp, ["api.read"], aud="123")).status_code == 401
    assert client.get("/api/v1/calendars", headers=token(idp, ["api.read"], iss="http://x.invalid")).status_code == 401
    assert client.get("/api/v1/calendars", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/v1/calendars", headers={"Authorization": "Basic abc"}).status_code == 401
    # a token never signs out the web session
    assert client.post("/auth/logout", headers=read).status_code == 403


def test_token_cache(client, idp):
    read = token(idp, ["api.read"], sub=OWNER, aud="999000000000000001")
    before = idp.introspections
    for _ in range(3):
        assert client.get("/api/v1/calendars", headers=read).status_code == 200
    assert idp.introspections == before + 1


def test_radicale_down(client, idp, dav):
    signin(client, idp)
    dav.stop()
    assert client.get("/api/health").status_code == 503
    r = client.get("/api/v1/events?from=2026-12-01&to=2026-12-02")
    assert r.status_code == 502 and r.json["error"] == "unavailable"


def test_without_api_file_nobody_gets_in(client, idp, api_file):
    api_file.unlink()
    assert signin(client, idp) == "/?login=unavailable"
    assert client.get("/api/v1/calendars", headers=token(idp, ["api.read"])).status_code == 401
