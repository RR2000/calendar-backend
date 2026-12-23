"""A small CalDAV client for the Radicale of the stack (http://radicale:5232, never through the internet).

The backend signs in as the CalDAV user of the person it acts for, with a key of its own (device "backend" in the keys
file of Radicale), so Radicale's rights (radicale/rights) still hold: it reaches only /<user>/ and the shared calendar,
mapped into the home as /<user>/famiglia/. Calendars are the collections right below /<user>/ that hold events
(VEVENT); their id is the last segment of the path. Items are addressed by their file name
in the collection (Apple uses <UUID>.ics). Every write uses the ETag (If-Match, or If-None-Match: * for a new file),
so a change made meanwhile on the phone is never overwritten.
"""
import base64
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav", "a": "http://apple.com/ns/ical/"}
SEGMENT = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,200}$")
MAX_BODY = 20_000_000

PROPFIND_CALENDARS = b"""<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:a="http://apple.com/ns/ical/">
<d:prop><d:resourcetype/><d:displayname/><a:calendar-color/><c:supported-calendar-component-set/></d:prop>
</d:propfind>"""

QUERY = """<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
<d:prop><d:getetag/><c:calendar-data/></d:prop>
<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">
<c:time-range start="{start}" end="{end}"/>
</c:comp-filter></c:comp-filter></c:filter>
</c:calendar-query>"""

MKCALENDAR = """<?xml version="1.0" encoding="utf-8"?>
<c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:a="http://apple.com/ns/ical/">
<d:set><d:prop><d:displayname>{name}</d:displayname><a:calendar-color>{color}</a:calendar-color>
<c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set></d:prop></d:set>
</c:mkcalendar>"""


class DavError(Exception):
    """Radicale did not answer, or answered something unexpected (502 to the client)."""


class Conflict(Exception):
    """The ETag no longer matches: somebody changed or deleted the item meanwhile (409)."""


class NotFound(Exception):
    pass


def valid_segment(s):
    return isinstance(s, str) and bool(SEGMENT.match(s)) and s not in (".", "..")


class Dav:
    def __init__(self, base, user, key, timeout=15):
        self.base, self.user, self.timeout = base.rstrip("/"), user, timeout
        self._auth = "Basic " + base64.b64encode(f"{user}:{key}".encode()).decode()

    def _path(self, *segments):
        for s in segments:
            if not valid_segment(s):
                raise NotFound()
        return "/" + "/".join(urllib.parse.quote(s, safe="") for s in (self.user, *segments)) + "/"

    def _req(self, method, path, body=None, headers=None):
        h = {"Authorization": self._auth, "User-Agent": "calendar-backend"}
        h.update(headers or {})
        if body is not None and "Content-Type" not in h:
            h["Content-Type"] = "application/xml; charset=utf-8"
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 - Radicale of the stack
                return r.status, r.headers, r.read(MAX_BODY)
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read(100_000)
        except (urllib.error.URLError, OSError) as e:
            raise DavError(f"Radicale unreachable ({type(e).__name__})") from None

    def ping(self):
        try:
            status, _, _ = self._req("OPTIONS", "/")
        except DavError:
            return False
        return status == 200

    def calendars(self):
        """[{id, name, color}] of the event calendars of the user, in name order; Radicale creates the principal (and
        the predefined calendar "personal") at the first request of the user."""
        status, _, body = self._req("PROPFIND", self._path(), PROPFIND_CALENDARS, {"Depth": "1"})
        if status != 207:
            raise DavError(f"PROPFIND of the calendars: {status}")
        out = []
        for resp in _multistatus(body):
            href = resp.findtext("d:href", "", NS)
            prop = _ok_prop(resp)
            if prop is None or prop.find("d:resourcetype/c:calendar", NS) is None:
                continue
            comps = {c.get("name") for c in prop.findall("c:supported-calendar-component-set/c:comp", NS)}
            if comps and "VEVENT" not in comps:
                continue  # a list of reminders (VTODO) of Apple
            cid = urllib.parse.unquote(href.rstrip("/").rsplit("/", 1)[-1])
            if not valid_segment(cid):
                continue
            color = (prop.findtext("a:calendar-color", "", NS) or "").strip()
            out.append({"id": cid, "name": (prop.findtext("d:displayname", "", NS) or "").strip() or cid,
                        "color": color[:7] if re.fullmatch(r"#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", color) else None})
        out.sort(key=lambda c: (c["id"] != "personal", c["name"].lower()))
        return out

    def make_calendar(self, cid, name, color="#7E0681FF"):
        status, _, _ = self._req("MKCALENDAR", self._path(cid), MKCALENDAR.format(
            name=_xml_text(name), color=_xml_text(color)).encode())
        if status not in (201, 405):  # 405: it is there already
            raise DavError(f"MKCALENDAR: {status}")

    def query(self, cid, start_utc, end_utc):
        """[(file name, etag, iCalendar text)] of the items of a calendar with an event in [start, end) (UTC)."""
        body = QUERY.format(start=start_utc.strftime("%Y%m%dT%H%M%SZ"), end=end_utc.strftime("%Y%m%dT%H%M%SZ"))
        status, _, raw = self._req("REPORT", self._path(cid), body.encode(), {"Depth": "1"})
        if status == 404:
            raise NotFound()
        if status != 207:
            raise DavError(f"REPORT: {status}")
        out = []
        for resp in _multistatus(raw):
            prop = _ok_prop(resp)
            if prop is None:
                continue
            name = urllib.parse.unquote(resp.findtext("d:href", "", NS).rstrip("/").rsplit("/", 1)[-1])
            data = prop.findtext("c:calendar-data", "", NS)
            if valid_segment(name) and data:
                out.append((name, (prop.findtext("d:getetag", "", NS) or "").strip(), data))
        return out

    def get(self, cid, name):
        status, headers, body = self._req("GET", self._path(cid, name).rstrip("/"))
        if status == 404:
            raise NotFound()
        if status != 200:
            raise DavError(f"GET: {status}")
        return (headers.get("ETag") or "").strip(), body.decode("utf-8", errors="replace")

    def put(self, cid, name, ics, etag=None):
        """Writes the item (new when etag is None); returns the new ETag."""
        h = {"Content-Type": "text/calendar; charset=utf-8"}
        if etag is None:
            h["If-None-Match"] = "*"
        else:
            h["If-Match"] = etag
        status, headers, body = self._req("PUT", self._path(cid, name).rstrip("/"), ics.encode("utf-8"), h)
        if status == 412:
            raise Conflict()
        if status == 404 or status == 409:
            raise NotFound()
        if status not in (200, 201, 204):
            raise DavError(f"PUT: {status}")
        return (headers.get("ETag") or "").strip()

    def delete(self, cid, name, etag):
        status, _, _ = self._req("DELETE", self._path(cid, name).rstrip("/"), headers={"If-Match": etag} if etag else {})
        if status == 412:
            raise Conflict()
        if status == 404:
            raise NotFound()
        if status not in (200, 204):
            raise DavError(f"DELETE: {status}")


def _multistatus(body):
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise DavError("Radicale sent XML that does not parse") from None
    return root.findall("d:response", NS)


def _ok_prop(resp):
    for ps in resp.findall("d:propstat", NS):
        if " 200 " in (ps.findtext("d:status", "", NS) + " "):
            return ps.find("d:prop", NS)
    return None


def _xml_text(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
