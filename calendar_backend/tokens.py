"""Bearer tokens of Zitadel (the assistant of ai., scripts): the same checks as the other apps of the house (ferraglia
docs/api-access.md). Introspection with the API application's client (Basic), cached 60 s by the SHA-256 of the token
(never the token). Required: active, iss = issuer, aud contains the project id of "api", one of the roles below. The
token acts for one person: its user (or the user it acts for, metadata acts_for) must be the owner (owner_subject of
the API application's file) or one of CALENDAR_PEOPLE, otherwise 403 NOT_OWNER. It then reaches only that person's own
calendars and the shared one (Famiglia), never another person's.

Roles (project "api" of Zitadel):
- api.read: GET and HEAD only;
- api.write: every method;
- calendar.write: POST /api/v1/events only (create an event, nothing else; reading still needs api.read). The assistant
  of ai. holds api.read and calendar.write: it reads, and creates an event after the person confirms in the chat; it
  can never change or delete one.
"""
import base64
import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .config import parse_people

ROLES = {"api.read", "api.write", "calendar.write"}
CACHE_SECONDS = 60
CACHE_MAX = 256
_cache = {}
_lock = threading.Lock()


class AuthError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


def api_client(cfg):
    try:
        with open(cfg["API_CLIENT_FILE"], encoding="utf-8") as f:
            c = json.load(f)
    except (OSError, ValueError):
        return None
    if isinstance(c, dict) and c.get("client_id") and c.get("client_secret") and str(c.get("project_id", "")).isdigit():
        return c
    return None


def owner(cfg):
    """The Zitadel user id whose calendar this is ("" when the API application's file is missing)."""
    return str((api_client(cfg) or {}).get("owner_subject") or "").strip()


def person(cfg, sub):
    """The CalDAV user of a Zitadel user id: the owner's (CALENDAR_DAV_USER), one of CALENDAR_PEOPLE, or None."""
    sub = str(sub or "").strip()
    if not sub:
        return None
    if sub == owner(cfg):
        return cfg["DAV_USER"]
    return parse_people(cfg["PEOPLE"]).get(sub)


def introspect(cfg, token):
    key = hashlib.sha256(token.encode()).hexdigest()
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    client = api_client(cfg)
    if not client or not cfg["OIDC_ISSUER"]:
        return None
    basic = base64.b64encode(f"{client['client_id']}:{client['client_secret']}".encode()).decode()
    req = urllib.request.Request(f"{cfg['OIDC_ISSUER']}/oauth/v2/introspect", method="POST",
                                 data=urllib.parse.urlencode({"token": token}).encode(),
                                 headers={"Authorization": "Basic " + basic,
                                          "Content-Type": "application/x-www-form-urlencoded",
                                          "Accept": "application/json", "User-Agent": "calendar-backend"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - issuer from the stack
            data = json.loads(r.read(1_000_000))
    except (urllib.error.URLError, OSError, ValueError):
        return None  # Zitadel unreachable: unauthenticated, nothing cached
    result = data if isinstance(data, dict) else {}
    with _lock:
        if len(_cache) >= CACHE_MAX:
            for k in [k for k, v in _cache.items() if v[0] <= now] or list(_cache)[:CACHE_MAX // 2]:
                _cache.pop(k, None)
        _cache[key] = (now + CACHE_SECONDS, result)
    return result


def principal(cfg, authorization):
    """{"sub", "acts_for", "roles", "user"} of a good token of a person of the calendar; AuthError otherwise."""
    auth = authorization or ""
    if not auth.lower().startswith("bearer ") or len(auth) > 4096:
        raise AuthError(401, "unauthorized")
    data = introspect(cfg, auth[7:].strip())
    client = api_client(cfg)
    if not data or not client or data.get("active") is not True \
            or str(data.get("iss", "")).rstrip("/") != cfg["OIDC_ISSUER"]:
        raise AuthError(401, "unauthorized")
    aud = data.get("aud") or []
    if isinstance(aud, str):
        aud = [aud]
    pid = str(client["project_id"])
    if pid not in aud:
        raise AuthError(401, "unauthorized")
    roles = data.get(f"urn:zitadel:iam:org:project:{pid}:roles") or data.get("urn:zitadel:iam:org:project:roles") or {}
    roles = ROLES.intersection(roles if isinstance(roles, (dict, list)) else [])
    if not roles:
        raise AuthError(403, "API_NO_ROLE")
    acts_for = ""
    meta = data.get("urn:zitadel:iam:user:metadata") or {}
    if isinstance(meta, dict) and meta.get("acts_for"):
        try:
            acts_for = base64.b64decode(meta["acts_for"]).decode()
        except ValueError:
            acts_for = "?"
    who = {"sub": str(data.get("sub", "?")), "acts_for": acts_for, "roles": roles}
    who["user"] = person(cfg, acts_for or who["sub"])
    if not who["user"]:
        raise AuthError(403, "NOT_OWNER")
    return who


def allowed(roles, method, path):
    """True when the roles of a token allow this request (module docstring)."""
    if "api.write" in roles:
        return True
    if method in ("GET", "HEAD"):
        return "api.read" in roles
    return method == "POST" and path == "/api/v1/events" and "calendar.write" in roles


def clear_cache():
    with _lock:
        _cache.clear()
