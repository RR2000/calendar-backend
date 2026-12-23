"""Several people on one calendar server: each person sees and changes only their own calendars and the shared one
(Famiglia), on the web page, with a token and with CalDAV; the owner's data of the first version (one owner) stays as
it is after the switch. Made-up people only (user-a, user-b, example.invalid)."""
import base64
import os
import shutil
import tempfile
import urllib.error
import urllib.request

import pytest

from calendar_backend import config as config_mod
from calendar_backend import create_app
from tests.conftest import (DEVICE_KEY, JSON, OTHER, PEOPLE, PERSON_A, PERSON_A_KEY, PERSON_A_SUB, PERSON_B,
                            PERSON_B_KEY, PERSON_B_SUB, USER, Radicale, signin, token)

EVENT = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//Phone//EN
BEGIN:VEVENT
UID:{uid}
DTSTAMP:20261201T080000Z
DTSTART:20261228T090000Z
DTEND:20261228T100000Z
SUMMARY:{title}
END:VEVENT
END:VCALENDAR
"""
MKCALENDAR = (b'<?xml version="1.0"?><c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
              b'<d:set><d:prop><d:displayname>Work</d:displayname></d:prop></d:set></c:mkcalendar>')
RANGE = "from=2026-12-28&to=2026-12-29"


def phone(dav, method, path, user, key, body=None, headers=None):
    """A request of a phone (CalDAV with the device's app password); returns (status, body)."""
    h = {"Authorization": "Basic " + base64.b64encode(f"{user}:{key}".encode()).decode()}
    if body is not None:
        h["Content-Type"] = "text/calendar" if method == "PUT" else "application/xml"
    h.update(headers or {})
    req = urllib.request.Request(dav.url + path, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def titles(resp):
    return sorted(e["title"] for e in resp.json["events"])


def as_person(app, idp, sub, name):
    c = app.test_client()
    assert signin(c, idp, sub=sub, name=name) == "/#/week"
    return c


def test_each_person_their_own_calendars_and_the_shared_one(app, client, idp, dav):
    a = as_person(app, idp, PERSON_A_SUB, "Person A")
    b = as_person(app, idp, PERSON_B_SUB, "Person B")
    assert a.get("/api/v1/me").json["davUser"] == PERSON_A and b.get("/api/v1/me").json["davUser"] == PERSON_B
    for c in (a, b):
        cals = c.get("/api/v1/calendars").json["calendars"]
        assert [(x["id"], x["shared"], x["default"]) for x in cals] == [("personal", False, True),
                                                                        ("famiglia", True, False)]
    # A: a private event (the default calendar) and one in Famiglia
    r = a.post("/api/v1/events", json={"title": "A private", "start": "2026-12-28T10:00"}, headers=JSON)
    assert r.status_code == 201 and r.json["event"]["calendar"] == "personal"
    private = r.json["event"]
    r = a.post("/api/v1/events", json={"title": "Family dinner", "start": "2026-12-28T20:00", "calendar": "famiglia"},
               headers=JSON)
    assert r.status_code == 201 and r.json["event"]["calendar"] == "famiglia"
    shared = r.json["event"]
    # B sees the shared one, never A's private one, and can change the shared one
    assert titles(b.get(f"/api/v1/events?{RANGE}")) == ["Family dinner"]
    assert b.put(f"/api/v1/events/personal/{private['href']}", json={"title": "x", "start": "2026-12-28T10:00",
                                                                      "etag": private["etag"]},
                 headers=JSON).status_code == 404
    assert b.delete(f"/api/v1/events/personal/{private['href']}?etag={private['etag']}",
                    headers=JSON).status_code == 404
    r = b.put(f"/api/v1/events/famiglia/{shared['href']}", json={"title": "Family dinner (8:30)",
                                                                  "start": "2026-12-28T20:30",
                                                                  "etag": shared["etag"]}, headers=JSON)
    assert r.status_code == 200, r.json
    # the owner sees the shared one too, and none of the others' private ones
    signin(client, idp)
    assert titles(client.get(f"/api/v1/events?{RANGE}")) == ["Family dinner (8:30)"]
    assert titles(a.get(f"/api/v1/events?{RANGE}")) == ["A private", "Family dinner (8:30)"]
    # the phones: the shared calendar is in each home as /<user>/famiglia/ (Apple finds it by itself), the private
    # calendars of somebody else are closed
    status, body = phone(dav, "PROPFIND", f"/{PERSON_B}/", PERSON_B, PERSON_B_KEY, headers={"Depth": "1"})
    assert status == 207 and f"/{PERSON_B}/famiglia/" in body and "Famiglia" in body
    assert phone(dav, "GET", f"/{PERSON_B}/famiglia/{shared['href']}", PERSON_B, PERSON_B_KEY)[0] == 200
    assert phone(dav, "PROPFIND", f"/{PERSON_A}/", PERSON_B, PERSON_B_KEY, headers={"Depth": "1"})[0] in (403, 404)
    assert phone(dav, "GET", f"/{PERSON_A}/personal/{private['href']}", PERSON_B, PERSON_B_KEY)[0] in (403, 404)
    assert phone(dav, "GET", f"/{USER}/personal/", PERSON_B, PERSON_B_KEY)[0] in (403, 404)
    status, _ = phone(dav, "PUT", f"/{PERSON_A}/personal/b.ics", PERSON_B, PERSON_B_KEY,
                      EVENT.format(uid="b", title="B was here").encode())
    assert status in (403, 404)
    # a phone adds to Famiglia; nobody deletes the shared calendar or adds calendars next to it
    status, _ = phone(dav, "PUT", f"/{PERSON_B}/famiglia/from-phone.ics", PERSON_B, PERSON_B_KEY,
                      EVENT.format(uid="from-phone", title="From the phone").encode())
    assert status == 201
    assert titles(a.get(f"/api/v1/events?{RANGE}&calendar=famiglia")) == ["Family dinner (8:30)", "From the phone"]
    assert phone(dav, "DELETE", f"/{PERSON_B}/famiglia/", PERSON_B, PERSON_B_KEY)[0] == 403
    assert phone(dav, "DELETE", "/famiglia/famiglia/", PERSON_B, PERSON_B_KEY)[0] in (403, 409)
    assert phone(dav, "DELETE", "/famiglia/", PERSON_B, PERSON_B_KEY)[0] == 403
    assert phone(dav, "MKCALENDAR", "/famiglia/other/", PERSON_B, PERSON_B_KEY, MKCALENDAR)[0] == 403
    assert titles(a.get(f"/api/v1/events?{RANGE}&calendar=famiglia")) == ["Family dinner (8:30)", "From the phone"]
    # nor shares anything of their own with a client (only the deploy writes sharing.csv)
    status, _ = phone(dav, "POST", "/.sharing/v1/map/create", PERSON_A, PERSON_A_KEY,
                      b'{"PathMapped": "/user-b/personal/", "PathOrToken": "/user-a/b/", "Permissions": "rw"}',
                      {"Content-Type": "application/json"})
    assert status == 403


def test_tokens_act_for_their_person(client, idp):
    # the assistant with the token of person A: A's calendars and Famiglia, nothing else
    assistant = token(idp, ["api.read", "calendar.write"], sub=PERSON_A_SUB)
    r = client.post("/api/v1/events", json={"title": "Dentist", "start": "2026-12-28T10:00"}, headers=assistant)
    assert r.status_code == 201 and r.json["event"]["calendar"] == "personal"
    r = client.post("/api/v1/events", json={"title": "School play", "start": "2026-12-28T17:00",
                                            "calendar": "famiglia"}, headers=assistant)
    assert r.status_code == 201 and r.json["event"]["calendar"] == "famiglia"
    assert titles(client.get(f"/api/v1/events?{RANGE}", headers=assistant)) == ["Dentist", "School play"]
    # B's token (acting for B) and the owner's: Famiglia only
    acting = token(idp, ["api.read"], sub="400000000000000009", acts_for=PERSON_B_SUB)
    assert titles(client.get(f"/api/v1/events?{RANGE}", headers=acting)) == ["School play"]
    assert titles(client.get(f"/api/v1/events?{RANGE}", headers=token(idp, ["api.read"]))) == ["School play"]
    # somebody who is not a person of the calendar
    r = client.get("/api/v1/calendars", headers=token(idp, ["api.read"], sub=OTHER))
    assert r.status_code == 403 and r.json["error"] == "NOT_OWNER"


def test_removed_person_is_out_at_the_next_request(app, idp, cfg):
    a = as_person(app, idp, PERSON_A_SUB, "Person A")
    assert a.get("/api/v1/me").status_code == 200
    cfg["PEOPLE"] = f"{PERSON_B}={PERSON_B_SUB}"
    assert a.get("/api/v1/me").status_code == 401
    assert signin(app.test_client(), idp, sub=PERSON_A_SUB) == "/?login=not-allowed"


@pytest.mark.parametrize("raw", ["famiglia=300000000000000005", "user-a=1,user-a=2", "user-a=1,user-c=1",
                                 "User=1", "user-a=abc", "user-a", f"{USER}=300000000000000005"])
def test_people_setting_refused(cfg, raw):
    with pytest.raises(config_mod.ConfigError):
        config_mod.check(dict(cfg, PEOPLE=raw))


def test_the_owners_data_of_the_first_version_stays_as_it_is(idp, api_file):
    """The calendar of the first version (one owner, rights owner_only, no sharing): the owner's phone made events in
    /raoul/personal/ and a second calendar /raoul/work/. After the switch to several people the same storage folder
    is used as it is: nothing moved, the phone and the web page still see everything."""
    tmp = tempfile.mkdtemp(prefix="cal")
    try:
        old = Radicale(tmp, old=True)
        assert phone(old, "PUT", f"/{USER}/personal/one.ics", USER, DEVICE_KEY,
                     EVENT.format(uid="one", title="Old one").encode())[0] == 201
        assert phone(old, "MKCALENDAR", f"/{USER}/work/", USER, DEVICE_KEY, MKCALENDAR)[0] == 201
        assert phone(old, "PUT", f"/{USER}/work/two.ics", USER, DEVICE_KEY,
                     EVENT.format(uid="two", title="Old two").encode())[0] == 201
        old.stop()
        before = owner_files(tmp)
        assert {"personal/one.ics", "work/two.ics"} <= set(before)

        new = Radicale(tmp)
        app = create_app(config_mod.load({
            "CALENDAR_BASE_URL": "http://localhost", "CALENDAR_OIDC_ISSUER": idp.issuer,
            "CALENDAR_OIDC_CLIENT_ID": "calendar", "CALENDAR_OIDC_ALLOW_HTTP": "1", "CALENDAR_COOKIE_SECURE": "0",
            "CALENDAR_API_CLIENT_FILE": str(api_file), "CALENDAR_DAV_URL": new.url, "CALENDAR_DAV_USER": USER,
            "CALENDAR_DAV_KEY": "b" * 40, "CALENDAR_SESSION_KEY": "s" * 40, "CALENDAR_PEOPLE": PEOPLE}))
        try:
            c = app.test_client()
            signin(c, idp)
            cals = c.get("/api/v1/calendars").json["calendars"]
            assert [x["id"] for x in cals] == ["personal", "work", "famiglia"]
            assert titles(c.get(f"/api/v1/events?{RANGE}")) == ["Old one", "Old two"]
            status, body = phone(new, "GET", f"/{USER}/personal/one.ics", USER, DEVICE_KEY)
            assert status == 200 and "SUMMARY:Old one" in body
            assert phone(new, "GET", f"/{USER}/work/two.ics", USER, DEVICE_KEY)[0] == 200
            # the owner's folder: the same files with the same contents (Famiglia lives in /famiglia/, not here)
            after = owner_files(tmp)
            assert {k: v for k, v in after.items() if k in before} == before and set(after) == set(before)
        finally:
            new.stop()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def owner_files(tmp):
    """{relative path: bytes} of the owner's collections in Radicale's storage, without Radicale's caches."""
    root = os.path.join(tmp, "collections", "collection-root", USER)
    out = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if not x.startswith(".Radicale.cache")]
        for f in files:
            if f.startswith(".Radicale.lock"):
                continue
            p = os.path.join(d, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root).replace(os.sep, "/")] = fh.read()
    return out
