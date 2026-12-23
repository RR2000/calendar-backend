"""calendar-backend: the JSON API of calendar.raoulrondinella.dev on top of Radicale (CalDAV).

Who reaches it (README, "Who signs in how"):
- the web page (calendar-app) with the session cookie of a person of the calendar (auth.py);
- the assistant of ai. and scripts with a Zitadel token of a person (tokens.py: introspection, roles);
- the phones and the Macs never come here: they speak CalDAV to Radicale directly, with their own app password.

Every request acts for one person (g.user, a CalDAV user): the backend signs in to Radicale as that user, so it sees
exactly what the person's phone sees: their own calendars and the shared one (Famiglia), never another person's.
"""
import time

from flask import Flask, g, jsonify, request

from . import auth, dav, events, tokens
from . import config as config_mod

FAMILY = config_mod.FAMILY_CALENDAR


class ApiError(Exception):
    def __init__(self, status, code, message, field=None):
        super().__init__(message)
        self.status, self.code, self.message, self.field = status, code, message, field


def create_app(cfg=None):
    cfg = cfg or config_mod.load()
    config_mod.check(cfg)
    tz = events.zone(cfg["TIMEZONE"])
    app = Flask(__name__)
    app.config["CALENDAR"] = cfg
    app.config["MAX_CONTENT_LENGTH"] = 32 * 1024
    app.json.ensure_ascii = False
    clients = {}
    family = {"ready": False}
    log = app.logger

    def dav_for(user):
        """The CalDAV client of one user (the backend's key works for every user, device "backend")."""
        if user not in clients:
            clients[user] = dav.Dav(cfg["DAV_URL"], user, cfg["DAV_KEY"])
        return clients[user]

    @app.before_request
    def before():
        g.t0, g.who, g.session, g.count, g.user = time.monotonic(), None, None, None, None
        p = request.path
        if not p.startswith(("/api/v1/", "/auth/logout")):
            return None
        if request.headers.get("Authorization"):
            if p.startswith("/auth/"):
                return jsonify({"error": "API_SESSION_ONLY", "message": "Only the web page signs out."}), 403
            try:
                who = tokens.principal(cfg, request.headers.get("Authorization"))
            except tokens.AuthError as e:
                return jsonify({"error": e.code, "message": "The token was refused."}), e.status
            if not tokens.allowed(who["roles"], request.method, p):
                code = "API_READ_ONLY" if "api.read" in who["roles"] else "API_NO_ROLE"
                return jsonify({"error": code, "message": "This token may not do that."}), 403
            g.who, g.user = {"kind": "token", "roles": sorted(who["roles"])}, who["user"]
            return None
        auth.load_session()
        if request.method not in ("GET", "HEAD"):
            # CSRF: the cookie is SameSite=Lax, and a change must come from the pages of this site, which send this
            # header (a form of another site cannot); a foreign Origin is refused too
            origin = request.headers.get("Origin")
            if (origin and origin.rstrip("/") != cfg["BASE_URL"]) or request.headers.get("X-Calendar") != "1":
                return jsonify({"error": "csrf", "message": "Refused: not sent by the calendar page."}), 403
        if p.startswith("/auth/"):
            return None
        if not g.session:
            return jsonify({"error": "unauthorized", "message": "Sign in first."}), 401
        g.who = {"kind": "session"}
        return None

    @app.after_request
    def after(resp):
        resp = auth.renew_cookie(resp)
        if request.path.startswith(("/api/", "/auth/")):
            resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        if request.path.startswith("/api/v1/"):
            # one line per API call: who (session or token, and the CalDAV user), method, route, outcome, how many
            # events; never contents, never a token
            route = request.url_rule.rule if request.url_rule else "?"
            kind = (g.who or {}).get("kind", "-")
            if g.get("user"):
                kind += ":" + g.user
            log.info("api %s %s %s %s%s %d ms", kind, request.method, route, resp.status_code,
                     f" {g.count} events" if g.count is not None else "", (time.monotonic() - g.t0) * 1000)
        return resp

    @app.errorhandler(ApiError)
    def api_error(e):
        body = {"error": e.code, "message": e.message}
        if e.field:
            body["field"] = e.field
        return jsonify(body), e.status

    @app.errorhandler(events.Invalid)
    def invalid(e):
        if e.field == "range":
            return jsonify({"error": "range", "message": e.message}), 400
        return jsonify({"error": "invalid", "field": e.field, "message": e.message}), 400

    @app.errorhandler(dav.DavError)
    def dav_down(e):
        log.warning("radicale: %s", e)
        return jsonify({"error": "unavailable", "message": "The calendar server does not answer."}), 502

    @app.errorhandler(dav.Conflict)
    def conflict(_):
        return jsonify({"error": "changed", "message": "Changed meanwhile somewhere else: load it again."}), 409

    @app.errorhandler(dav.NotFound)
    def not_found(_):
        return jsonify({"error": "not_found", "message": "Not there (any more)."}), 404

    @app.errorhandler(413)
    def too_big(_):
        return jsonify({"error": "too_large", "message": "Too large."}), 413

    @app.get("/api/health")
    def health():
        ok = dav_for(cfg["DAV_USER"]).ping()
        return jsonify({"ok": ok}), 200 if ok else 503

    app.get("/auth/login")(auth.login)
    app.get("/auth/callback")(auth.callback)
    app.post("/auth/logout")(auth.logout)

    @app.get("/api/v1/me")
    def me():
        s = g.session or {}
        return jsonify({"user": g.user, "name": s.get("name"), "email": s.get("email"),
                        "davUrl": cfg["DAV_PUBLIC_URL"], "davUser": g.user, "timezone": cfg["TIMEZONE"],
                        "envLabel": cfg["ENV_LABEL"]})

    def ensure_family():
        """The shared calendar /famiglia/famiglia/, made once by the backend as the user famiglia (radicale/rights)."""
        if family["ready"] or not cfg["FAMILY_NAME"]:
            return False
        dav_for(config_mod.FAMILY_USER).make_calendar(FAMILY, cfg["FAMILY_NAME"], color="#2E7D32FF")
        family["ready"] = True
        return True

    def calendars():
        """The person's own event calendars (the default first) and then the shared one, when the deploy maps it into
        their home (sharing.csv); never anybody else's."""
        radicale = dav_for(g.user)
        cals = radicale.calendars()
        if not any(c["id"] != FAMILY for c in cals):
            # a principal without any event calendar (new person, or emptied on the phone): the default comes back
            radicale.make_calendar("personal", "Personal")
            cals = radicale.calendars()
        if cfg["FAMILY_NAME"] and not any(c["id"] == FAMILY for c in cals) and ensure_family():
            cals = radicale.calendars()
        cals = [dict(c, shared=c["id"] == FAMILY) for c in cals]
        cals.sort(key=lambda c: c["shared"])
        return cals

    @app.get("/api/v1/calendars")
    def list_calendars():
        cals = calendars()
        return jsonify({"calendars": [dict(c, default=(i == 0)) for i, c in enumerate(cals)]})

    def calendar_id(wanted, cals):
        if not wanted:
            return cals[0]["id"]
        if wanted not in {c["id"] for c in cals}:
            raise ApiError(400, "invalid", "No such calendar.", field="calendar")
        return wanted

    @app.get("/api/v1/events")
    def list_events():
        start, end = events.parse_range(request.args, tz)
        cals = calendars()
        radicale = dav_for(g.user)
        wanted = request.args.get("calendar")
        ids = [calendar_id(wanted, cals)] if wanted else [c["id"] for c in cals]
        found = []
        for cid in ids:
            for name, etag, ics in radicale.query(cid, start.astimezone(events.timezone.utc),
                                                  end.astimezone(events.timezone.utc)):
                found += events.occurrences(cid, name, etag, ics, start, end, tz)
        found.sort(key=events.sort_key)
        g.count = len(found)
        return jsonify({"from": _iso_range(request.args.get("from"), start), "to": _iso_range(request.args.get("to"), end),
                        "timezone": cfg["TIMEZONE"], "events": found})

    def body():
        b = request.get_json(silent=True)
        if not isinstance(b, dict):
            raise ApiError(400, "invalid", "A JSON object is expected.", field="body")
        return b

    def one_event(cid, name, etag, ics, f):
        """The event as JSON right after a write (its first occurrence from the start of the change)."""
        start = f["start"] if isinstance(f["start"], events.datetime) else events.datetime.combine(f["start"], events.time(0), tz)
        found = events.occurrences(cid, name, etag, ics, start - events.timedelta(days=1),
                                   start + events.timedelta(days=events.MAX_EVENT_DAYS + 1), tz)
        if not found:
            # a repeating event whose occurrences are elsewhere: the item itself still is what was written
            return {"id": f"{cid}/{name}", "calendar": cid, "href": name, "title": f["title"], "etag": etag}
        return found[0]

    @app.post("/api/v1/events")
    def create_event():
        b = body()
        cals = calendars()
        cid = calendar_id(b.get("calendar"), cals)
        radicale = dav_for(g.user)
        f = events.parse_fields(b, tz)
        name, ics = events.new_item(f, cfg["TIMEZONE"])
        etag = radicale.put(cid, name, ics)
        if not etag:
            etag, ics = radicale.get(cid, name)
        g.count = 1
        return jsonify({"event": one_event(cid, name, etag, ics, f)}), 201

    @app.put("/api/v1/events/<cid>/<name>")
    def change_event(cid, name):
        b = body()
        if not isinstance(b.get("etag"), str) or not b["etag"]:
            raise ApiError(400, "invalid", "The etag of the event is required.", field="etag")
        radicale = dav_for(g.user)
        etag, ics = radicale.get(cid, name)
        if etag != b["etag"]:
            raise dav.Conflict()
        f = events.parse_fields(b, tz)
        new_ics, _ = events.changed_item(ics, f, cfg["TIMEZONE"])
        new_etag = radicale.put(cid, name, new_ics, etag=etag)
        if not new_etag:
            new_etag, new_ics = radicale.get(cid, name)
        g.count = 1
        return jsonify({"event": one_event(cid, name, new_etag, new_ics, f)})

    @app.delete("/api/v1/events/<cid>/<name>")
    def delete_event(cid, name):
        etag = request.args.get("etag") or ""
        if not etag:
            raise ApiError(400, "invalid", "The etag of the event is required.", field="etag")
        dav_for(g.user).delete(cid, name, etag)
        g.count = 1
        return "", 204

    return app


def _iso_range(raw, value):
    return raw if raw and len(raw) == 10 else value.isoformat(timespec="seconds")
