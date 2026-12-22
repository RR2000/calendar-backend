"""The authentication plugin of Radicale (radicale/calendar_keys.py) inside a real Radicale: device keys, the keys file
read again when it changes, wrong keys refused with a delay, other users' collections closed, Apple's discovery."""
import base64
import time
import urllib.error
import urllib.request

from calendar_keys import parse

from tests.conftest import BACKEND_KEY, DEVICE_KEY, MAC_KEY, USER, digest

PROPFIND = b'<?xml version="1.0"?><propfind xmlns="DAV:"><prop><current-user-principal/></prop></propfind>'


def call(dav, method, path, user=USER, key=DEVICE_KEY, body=None, headers=None):
    h = dict(headers or {})
    if user is not None:
        h["Authorization"] = "Basic " + base64.b64encode(f"{user}:{key}".encode()).decode()
    req = urllib.request.Request(dav.url + path, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, dict(r.headers), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode()


def test_parse_skips_bad_lines():
    keys, bad = parse(f"# c\n\nraoul iphone {digest('x' * 32)}\nRaoul mac {digest('y')}\nraoul mac short\nraoul\n")
    assert list(keys) == ["raoul"] and keys["raoul"][0][0] == "iphone" and bad == 3


def test_device_key_signs_in_and_finds_the_calendar(dav):
    status, _, body = call(dav, "PROPFIND", "/", body=PROPFIND, headers={"Depth": "0", "X-Script-Name": "/dav"})
    assert status == 207 and "<href>/dav/raoul/</href>" in body
    # the predefined calendar is there at the first sign-in
    status, _, body = call(dav, "PROPFIND", "/raoul/", headers={"Depth": "1"})
    assert status == 207 and "/raoul/personal/" in body and "Personal" in body


def test_wrong_key_refused_after_a_delay(dav):
    t = time.monotonic()
    assert call(dav, "PROPFIND", "/raoul/", key="w" * 40, headers={"Depth": "0"})[0] == 401
    assert time.monotonic() - t >= 0.9
    assert call(dav, "PROPFIND", "/raoul/", key="short", headers={"Depth": "0"})[0] == 401
    assert call(dav, "PROPFIND", "/raoul/", user="mallory", key=DEVICE_KEY, headers={"Depth": "0"})[0] == 401
    # no credentials at all: Radicale asks for them
    status, headers, _ = call(dav, "PROPFIND", "/raoul/", user=None, headers={"Depth": "0"})
    assert status == 401 and "Basic" in headers.get("WWW-Authenticate", "")


def test_keys_file_read_again(dav):
    assert call(dav, "PROPFIND", "/raoul/", key=MAC_KEY, headers={"Depth": "0"})[0] == 401
    dav.keys({"backend": BACKEND_KEY, "iphone": DEVICE_KEY, "mac": MAC_KEY})
    assert call(dav, "PROPFIND", "/raoul/", key=MAC_KEY, headers={"Depth": "0"})[0] == 207
    # the iPhone revoked: refused from the next request on, the Mac goes on
    dav.keys({"backend": BACKEND_KEY, "mac": MAC_KEY})
    assert call(dav, "PROPFIND", "/raoul/", key=DEVICE_KEY, headers={"Depth": "0"})[0] == 401
    assert call(dav, "PROPFIND", "/raoul/", key=MAC_KEY, headers={"Depth": "0"})[0] == 207


def test_keys_of_another_user_do_not_open_this_one(dav):
    dav.keys({"phone": "other" + "9" * 35}, user="bob")
    assert call(dav, "PROPFIND", "/raoul/", user="bob", key="other" + "9" * 35, headers={"Depth": "0"})[0] == 403
    assert call(dav, "PROPFIND", "/raoul/", user="raoul", key="other" + "9" * 35, headers={"Depth": "0"})[0] == 401


def test_owner_only_rights(dav):
    dav.keys({"iphone": DEVICE_KEY, "phone": "bobkey" + "3" * 34}, user="raoul")
    with open(dav.keys_path, "a", encoding="utf-8") as f:
        f.write(f"bob phone {digest('bobkey' + '3' * 34)}\n")
    assert call(dav, "PROPFIND", "/raoul/", headers={"Depth": "0"})[0] == 207
    assert call(dav, "PROPFIND", "/raoul/", user="bob", key="bobkey" + "3" * 34, headers={"Depth": "0"})[0] == 403


def test_well_known_and_no_web_interface(dav):
    status, headers, _ = call(dav, "PROPFIND", "/.well-known/caldav", headers={"X-Script-Name": "/dav", "Depth": "0"})
    assert status == 301 and headers["Location"] == "/dav/"
    # web type none: a line of plain text, never the web interface of Radicale
    status, headers, body = call(dav, "GET", "/.web/")
    assert headers.get("Content-Type", "").startswith("text/plain") and "<html" not in body.lower()
    assert call(dav, "OPTIONS", "/", user=None)[0] == 200
