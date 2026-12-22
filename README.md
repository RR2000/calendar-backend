# calendar-backend

The server side of **calendar.raoulrondinella.dev**: a CalDAV calendar of our own (Radicale) that the iPhone and the
Mac sync natively, plus a small JSON API for the web page ([RR2000/calendar-app](https://github.com/RR2000/calendar-app))
and for the assistant of ai.raoulrondinella.dev. It runs in the stack `calendar` of
[ferraglia](https://github.com/RR2000/ferraglia) (private), on prod.

Two images, built by the CI from this repo:

| image | what |
|---|---|
| `ghcr.io/rr2000/calendar-backend` | the API (Flask, gunicorn) on 8080 |
| `ghcr.io/rr2000/calendar-backend-radicale` | Radicale 3.9.4 (official image, fixed digest) with the plugin `radicale/calendar_keys.py` and `radicale/config`, on 5232 |

## Who signs in how

```
iPhone / Mac (Apple Calendar) --CalDAV, Basic: user + app password of that device--> nginx /dav/ --> Radicale
browser --passkey at Zitadel (PKCE)--> /auth/* of the API --session cookie--> /api/v1/* --> Radicale (key "backend")
assistant of ai. --Zitadel token of the person (introspection, roles)--> /api/v1/* --> Radicale (key "backend")
```

- **Apple devices** cannot do passkeys in CalDAV, so each device has its own app password (a key of 40 random
  characters), only for the calendar. Radicale knows only their SHA-256, one line per key in the keys file
  (`<user> <device> <sha256>`, `CALENDAR_KEYS_FILE`, read again whenever it changes): removing a line locks that device
  out at once, the others go on. The keys themselves are made and kept outside this repo (in ferraglia: OpenBao and a QR
  for the phone). A refused login waits one second and is logged without the password; Radicale's rights are
  `owner_only` (a user sees only `/<user>/`), its web interface and sharing are off.
- **The web page** signs in with Zitadel (authorization code with PKCE, public client, `oidc.py`). Only the owner gets
  a session: a verified e-mail and the Zitadel user id `owner_subject` of the API application's file (below). The
  session is a signed cookie (HttpOnly, Secure, SameSite=Lax, rolling `CALENDAR_SESSION_DAYS`); every change must carry
  the header `X-Calendar: 1` (CSRF) and no foreign `Origin`.
- **Tokens** (the assistant, scripts): `Authorization: Bearer <Zitadel token>`, checked like every app of the house
  (ferraglia `docs/api-access.md`): introspection with the API application (cached 60 s by the hash of the token), the
  issuer, the audience of the project `api`, the identity (`acts_for` or `sub`) equal to `owner_subject` (else 403
  `NOT_OWNER`), and the roles:

  | role | allows |
  |---|---|
  | `api.read` | GET and HEAD |
  | `api.write` | everything |
  | `calendar.write` | `POST /api/v1/events` only: create an event, never change or delete one |

  The assistant holds `api.read` and `calendar.write`. Anything else: 403 `API_READ_ONLY` / `API_NO_ROLE`. A token
  never signs out the web session (`API_SESSION_ONLY`).
- The API talks to Radicale on the network of the stack as the owner's CalDAV user with a key of its own (device
  `backend`), so Radicale's own rights hold for it too.

## API

All JSON; errors `{"error": code, "message": text, "field"?: name}`. Times are in the calendar's zone
(`CALENDAR_TIMEZONE`, default Europe/Rome) with their offset; all-day events are dates with an exclusive end.

| route | |
|---|---|
| `GET /api/health` | 200, or 503 when Radicale does not answer |
| `GET /auth/login?next=/path`, `GET /auth/callback`, `POST /auth/logout` | the sign-in of the page |
| `GET /api/v1/me` | `user`, `name`, `email`, `davUrl`, `davUser`, `timezone`, `envLabel` |
| `GET /api/v1/calendars` | the event calendars of the owner (`personal` is made when there is none) |
| `GET /api/v1/events?from=YYYY-MM-DD&to=YYYY-MM-DD[&calendar=id]` | every occurrence in the range (`to` exclusive, at most 92 days), recurrences expanded |
| `POST /api/v1/events` | `{calendar?, title, start, end?, allDay?, location?, notes?}`: 201 with the event |
| `PUT /api/v1/events/<calendar>/<href>` | the same fields and `etag`; 409 `changed` when the phone changed it meanwhile; of a repeating event only title, place and notes change |
| `DELETE /api/v1/events/<calendar>/<href>?etag=` | 204; a repeating event goes with its whole series |

An event: `id` (`<calendar>/<href>`), `calendar`, `href`, `uid`, `title`, `start`, `end`, `allDay`, `location`,
`notes`, `recurring`, `recurrenceId`, `etag`. New events are written with `TZID` and a compact `VTIMEZONE`; a change
keeps whatever the phone put in the item (alarms, attendees, X- properties). One log line per API call (who: session or
token, route, status, number of events), never contents or tokens.

## Configuration (environment)

| variable | |
|---|---|
| `CALENDAR_BASE_URL` | `https://calendar.raoulrondinella.dev` |
| `CALENDAR_OIDC_ISSUER`, `CALENDAR_OIDC_CLIENT_ID` | Zitadel and the web application (PKCE, no secret) |
| `CALENDAR_API_CLIENT_FILE` | JSON of the API application: `client_id`, `client_secret`, `project_id`, `owner_subject` (default `/run/api/client.json`); missing = no token accepted and nobody signs in |
| `CALENDAR_DAV_URL`, `CALENDAR_DAV_USER`, `CALENDAR_DAV_KEY` | Radicale (`http://radicale:5232`), the owner's CalDAV user, the key of the backend (32+ characters) |
| `CALENDAR_DAV_PUBLIC_URL` | what the page tells the phone (default `<base>/dav/`) |
| `CALENDAR_SESSION_KEY` | signs the session cookie (32+ characters, made on the host) |
| `CALENDAR_TIMEZONE`, `CALENDAR_SESSION_DAYS`, `CALENDAR_ENV_LABEL` | Europe/Rome, 30, a badge for test copies |

Radicale: `CALENDAR_KEYS_FILE` (default `/run/calendar/keys`; mount the folder, not the file), data in
`/var/lib/radicale/collections`.

## Development

```
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
ruff check . && python -m pytest -q
```

The tests start a real Radicale (the same version as the image, `requirements-dev.txt`) with `radicale/config` and the
plugin, and a fake Zitadel (`tests/fake_idp.py`): sign-in of the owner only, events in a range across summer time,
all-day events, a weekly event written as the phone does (RRULE, EXDATE, an alarm) expanded and changed without losing
its series, ETag conflicts, CSRF, every token role, the introspection cache, Radicale down.

Updating Radicale: read the CHANGELOG of every version in between, then the version in `requirements-dev.txt` and the
tag and digest in `radicale/Dockerfile` together, in one PR.

## License

MIT, see [LICENSE](LICENSE).
