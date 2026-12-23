"""Test helpers: a real Radicale (the version of the image, with radicale/config, radicale/rights and the plugin
calendar_keys) on 127.0.0.1 with a temporary storage and a sharing.csv like the deploy writes it, the fake Zitadel, and
the app on top. Made-up people only (example.invalid, user-a and user-b)."""
import hashlib
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading
import urllib.parse
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "radicale"))

import radicale  # noqa: E402
import radicale.config as radicale_config  # noqa: E402

from calendar_backend import config as config_mod  # noqa: E402
from calendar_backend import create_app, tokens  # noqa: E402
from tests.fake_idp import API_CLIENT, FakeIdp  # noqa: E402

OWNER = "300000000000000001"
OTHER = "300000000000000002"
PROJECT = "999000000000000001"
USER = "raoul"
# two more made-up people of the house (CALENDAR_PEOPLE), each with a phone
PERSON_A, PERSON_A_SUB, PERSON_A_KEY = "user-a", "300000000000000003", "PhoneA" + "4" * 34
PERSON_B, PERSON_B_SUB, PERSON_B_KEY = "user-b", "300000000000000004", "PhoneB" + "5" * 34
PEOPLE = f"{PERSON_A}={PERSON_A_SUB},{PERSON_B}={PERSON_B_SUB}"
FAMILY_USER = "famiglia"
BACKEND_KEY = "b" * 40
DEVICE_KEY = "PhoneKey" + "1" * 32
MAC_KEY = "MacKey" + "2" * 34
JSON = {"X-Calendar": "1"}


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


class Quiet(WSGIRequestHandler):
    def log_message(self, *a):
        pass


class ThreadedWSGI(socketserver.ThreadingMixIn, WSGIServer):
    daemon_threads = True


SHARING_HEADER = ("ShareType;PathOrToken;PathMapped;Conversion;Owner;User;Permissions;EnabledByOwner;EnabledByUser;"
                  "HiddenByOwner;HiddenByUser;TimestampCreated;TimestampUpdated;Properties;Actions")


def sharing_csv(users):
    """The sharing database the deploy writes: the shared calendar mapped into the home of every person."""
    rows = [f"map;/{u}/famiglia/;/famiglia/famiglia/;none;famiglia;{u};rw;True;True;False;False;0;0;{{}};{{}}"
            for u in users]
    return "\n".join([SHARING_HEADER, *rows]) + "\n"


class Radicale:
    """Radicale on a free port; keys() rewrites the keys file like the deploy does. old=True: the configuration of the
    first version (one owner: rights owner_only, no sharing), to prove the switch leaves the owner's data as it is."""

    def __init__(self, tmp, old=False):
        self.dir = tmp
        self.keys_path = os.path.join(tmp, "keys")
        os.environ["CALENDAR_KEYS_FILE"] = self.keys_path
        self.others = {PERSON_A: {"backend": BACKEND_KEY, "phone": PERSON_A_KEY},
                       PERSON_B: {"backend": BACKEND_KEY, "phone": PERSON_B_KEY},
                       FAMILY_USER: {"backend": BACKEND_KEY}}
        self.keys({"backend": BACKEND_KEY, "iphone": DEVICE_KEY})
        sharing = os.path.join(tmp, "sharing.csv")
        with open(sharing, "w", encoding="utf-8", newline="") as f:
            f.write(sharing_csv([USER, PERSON_A, PERSON_B]))
        conf = radicale_config.load([(os.path.join(ROOT, "radicale", "config"), False)])
        conf.update({"storage": {"filesystem_folder": os.path.join(tmp, "collections")},
                     "server": {"type": "builtin"},
                     "rights": {"file": os.path.join(ROOT, "radicale", "rights")},
                     "sharing": {"database_path": sharing}}, "tests", privileged=True)
        if old:
            conf.update({"rights": {"type": "owner_only"}, "sharing": {"type": "none"}}, "tests-old", privileged=True)
        self.app = radicale.Application(conf)
        self.srv = make_server("127.0.0.1", 0, self.app, server_class=ThreadedWSGI, handler_class=Quiet)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def keys(self, devices, user=USER):
        """The keys file: these devices of this user, and the other people's (unchanged)."""
        tmp = self.keys_path + ".new"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("# made by the tests\n")
            for u, devs in [(user, devices), *((o, d) for o, d in self.others.items() if o != user)]:
                for device, key in devs.items():
                    f.write(f"{u} {device} {digest(key)}\n")
        os.replace(tmp, self.keys_path)

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture()
def dav():
    # a short path: Radicale's cache files are deep, and Windows (a developer's PC) limits paths to 260 characters
    tmp = tempfile.mkdtemp(prefix="cal")
    r = Radicale(tmp)
    yield r
    r.stop()
    shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture(scope="session")
def idp():
    i = FakeIdp().start()
    yield i
    i.stop()


@pytest.fixture()
def api_file(tmp_path):
    path = tmp_path / "client.json"
    path.write_text(json.dumps({"client_id": API_CLIENT[0], "client_secret": API_CLIENT[1], "project_id": PROJECT,
                                "owner_subject": OWNER}))
    return path


@pytest.fixture()
def cfg(dav, idp, api_file):
    c = config_mod.load({
        "CALENDAR_BASE_URL": "http://localhost", "CALENDAR_OIDC_ISSUER": idp.issuer, "CALENDAR_OIDC_CLIENT_ID": "calendar",
        "CALENDAR_OIDC_ALLOW_HTTP": "1", "CALENDAR_COOKIE_SECURE": "0", "CALENDAR_API_CLIENT_FILE": str(api_file),
        "CALENDAR_DAV_URL": dav.url, "CALENDAR_DAV_USER": USER, "CALENDAR_DAV_KEY": BACKEND_KEY, "CALENDAR_PEOPLE": PEOPLE,
        "CALENDAR_SESSION_KEY": "s" * 40, "CALENDAR_ENV_LABEL": "test",
    })
    tokens.clear_cache()
    from calendar_backend import oidc
    oidc.forget_discovery()
    return c


@pytest.fixture()
def app(cfg):
    return create_app(cfg)


@pytest.fixture()
def client(app):
    return app.test_client()


def signin(client, idp, sub=OWNER, verified=True, name="Test Owner"):
    """The whole sign-in as a browser does it; returns the final redirect of the callback."""
    idp.next_user = {"sub": sub, "email": f"u{sub[-1]}@example.invalid", "email_verified": verified, "name": name}
    r = client.get("/auth/login?next=/%23/week")
    assert r.status_code == 302, r.data
    back = urllib.parse.urlsplit(idp.authorize(r.headers["Location"]))
    r = client.get(back.path + "?" + back.query)
    assert r.status_code == 302
    return r.headers["Location"]


def token(idp, roles, sub=OWNER, active=True, aud=PROJECT, acts_for=None, iss=None):
    """A made-up API token of Zitadel with these roles; returns the Authorization header."""
    tok = "tok-" + hashlib.sha256(f"{roles}{sub}{active}{aud}{acts_for}{iss}".encode()).hexdigest()[:40]
    data = {"active": active, "iss": iss or idp.issuer, "sub": sub, "aud": [aud, "other"],
            f"urn:zitadel:iam:org:project:{PROJECT}:roles": {r: {"1": "x"} for r in roles}}
    if acts_for:
        import base64
        data["urn:zitadel:iam:user:metadata"] = {"acts_for": base64.b64encode(acts_for.encode()).decode()}
    idp.api_tokens[tok] = data
    return {"Authorization": "Bearer " + tok}
