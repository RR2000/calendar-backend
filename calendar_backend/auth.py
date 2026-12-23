"""Sign-in of the web page with Zitadel and the session cookie.

- /auth/login: starts the authorization code flow with PKCE. State, nonce and verifier travel in a signed cookie
  (10 minutes, HttpOnly, path /auth/), so the backend needs no database.
- /auth/callback: the person must have a verified e-mail and be a person of the calendar: the owner (owner_subject of the
  API application's file, the same identity the tokens are checked against) or one of CALENDAR_PEOPLE; anybody else
  goes back to /?login=not-allowed without a session.
- The session is a signed cookie (HttpOnly, Secure, SameSite=Lax) with the Zitadel subject, name, e-mail and the ID
  token for the logout; rolling, SESSION_DAYS from the last visit. Every request maps the subject again to its CalDAV
  user (g.user): somebody removed from the calendar is out at the next request. A new CALENDAR_SESSION_KEY on the host ends every session at once.
"""
import secrets
import time

from flask import current_app, g, jsonify, make_response, redirect, request
from itsdangerous import BadSignature, URLSafeTimedSerializer

from . import oidc, tokens

SESSION = "calendar_session"
LOGIN = "calendar_login"
LOGIN_SECONDS = 600
RENEW_SECONDS = 12 * 3600


def _cfg():
    return current_app.config["CALENDAR"]


def _signer(salt):
    return URLSafeTimedSerializer(_cfg()["SESSION_KEY"], salt=salt)


def _safe_next(path):
    # only paths of this site; the app keeps its view in the hash, which the browser keeps anyway
    if not path or not path.startswith("/") or path.startswith("//") or "\\" in path or path.startswith("/auth/"):
        return "/"
    return path[:200]


def login():
    cfg = _cfg()
    try:
        url, state, nonce, verifier = oidc.start(cfg)
    except oidc.OidcError as e:
        current_app.logger.warning("login: %s", e)
        return redirect("/?login=unavailable")
    saved = _signer("calendar-login").dumps({"s": state, "n": nonce, "v": verifier,
                                             "next": _safe_next(request.args.get("next"))})
    resp = redirect(url)
    resp.headers["Cache-Control"] = "no-store"
    resp.set_cookie(LOGIN, saved, max_age=LOGIN_SECONDS, path="/auth/", secure=cfg["COOKIE_SECURE"], httponly=True,
                    samesite="Lax")
    return resp


def callback():
    cfg = _cfg()
    try:
        saved = _signer("calendar-login").loads(request.cookies.get(LOGIN, ""), max_age=LOGIN_SECONDS)
    except BadSignature:
        saved = None
    state, code = request.args.get("state", ""), request.args.get("code", "")
    if not saved or not code or not secrets.compare_digest(str(saved.get("s", "")), state):
        return _back("/?login=expired")
    try:
        person, id_token = oidc.finish(cfg, saved, code)
    except oidc.OidcError as e:
        current_app.logger.warning("callback: %s", e)
        return _back("/?login=failed")
    if not tokens.owner(cfg):
        current_app.logger.warning("callback: no owner_subject (the API application's file is missing)")
        return _back("/?login=unavailable")
    if not person["email_verified"] or not tokens.person(cfg, person["sub"]):
        current_app.logger.info("callback: not a person of this calendar, refused")
        return _back("/?login=not-allowed")
    resp = _back(saved.get("next") or "/")
    _set_session(resp, {"sub": person["sub"], "name": person["name"], "email": person["email"], "idt": id_token,
                        "t": int(time.time())})
    current_app.logger.info("callback: %s signed in", tokens.person(cfg, person["sub"]))
    return resp


def _back(location):
    resp = redirect(location)
    resp.headers["Cache-Control"] = "no-store"
    resp.delete_cookie(LOGIN, path="/auth/")
    return resp


def _set_session(resp, data):
    cfg = _cfg()
    resp.set_cookie(SESSION, _signer("calendar-session").dumps(data), max_age=cfg["SESSION_DAYS"] * 86400, path="/",
                    secure=cfg["COOKIE_SECURE"], httponly=True, samesite="Lax")


def logout():
    data = _read_session()
    url = oidc.logout_url(_cfg(), data.get("idt")) if data else None
    resp = make_response(jsonify({"redirect": url or "/"}))
    resp.delete_cookie(SESSION, path="/")
    return resp


def _read_session():
    raw = request.cookies.get(SESSION)
    if not raw:
        return None
    try:
        data = _signer("calendar-session").loads(raw, max_age=_cfg()["SESSION_DAYS"] * 86400)
    except BadSignature:
        return None
    return data if isinstance(data, dict) and data.get("sub") else None


def load_session():
    """Before each API request: g.session and g.user (the CalDAV user of the person signed in), or None; the cookie is
    renewed after 12 hours."""
    g.session, g.user = None, None
    data = _read_session()
    if not data:
        return
    user = tokens.person(_cfg(), data["sub"])
    if not user or not tokens.owner(_cfg()):
        return  # no longer a person of the calendar (or the API file is gone): the session is ignored
    g.session, g.user = data, user
    if time.time() - int(data.get("t") or 0) > RENEW_SECONDS:
        g.renew = dict(data, t=int(time.time()))


def renew_cookie(resp):
    if getattr(g, "renew", None):
        _set_session(resp, g.renew)
    return resp
