"""Settings from environment variables (README, "Configuration")."""
import os
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ConfigError(Exception):
    pass


def load(env=None):
    e = dict(os.environ if env is None else env)
    base = e.get("CALENDAR_BASE_URL", "https://calendar.raoulrondinella.dev").rstrip("/")
    return {
        "BASE_URL": base,
        "ENV_LABEL": e.get("CALENDAR_ENV_LABEL", ""),
        # sign-in of the web page: Zitadel, authorization code with PKCE (public client, no secret)
        "OIDC_ISSUER": e.get("CALENDAR_OIDC_ISSUER", "").rstrip("/"),
        "OIDC_CLIENT_ID": e.get("CALENDAR_OIDC_CLIENT_ID", ""),
        "OIDC_CLIENT_SECRET": e.get("CALENDAR_OIDC_CLIENT_SECRET", ""),
        "OIDC_ALLOW_HTTP": e.get("CALENDAR_OIDC_ALLOW_HTTP", "") == "1",
        # the API application of Zitadel (introspection of the tokens of the assistant and of scripts): client id,
        # secret, project id of "api" and owner_subject, the Zitadel user whose calendar this is. Written on the host by
        # the auth config of ferraglia. Without it: no token is accepted and nobody can sign in.
        "API_CLIENT_FILE": e.get("CALENDAR_API_CLIENT_FILE", "/run/api/client.json"),
        # Radicale on the network of the stack, the CalDAV user of the owner and the key of the backend (a key of its
        # own in the keys file of Radicale, device "backend")
        "DAV_URL": e.get("CALENDAR_DAV_URL", "http://radicale:5232").rstrip("/"),
        "DAV_USER": e.get("CALENDAR_DAV_USER", ""),
        "DAV_KEY": e.get("CALENDAR_DAV_KEY", ""),
        # what the phone and the Mac are told to use (the page shows it)
        "DAV_PUBLIC_URL": e.get("CALENDAR_DAV_PUBLIC_URL", base + "/dav/"),
        "TIMEZONE": e.get("CALENDAR_TIMEZONE", "Europe/Rome"),
        # the session cookie is signed with this key (made on the host, never in the repo); a new key ends every session
        "SESSION_KEY": e.get("CALENDAR_SESSION_KEY", ""),
        # rolling session: every visit extends it
        "SESSION_DAYS": int(e.get("CALENDAR_SESSION_DAYS", "30")),
        "COOKIE_SECURE": e.get("CALENDAR_COOKIE_SECURE", "1") == "1",
        "TESTING": False,
    }


def check(c):
    """Refuse to start with a missing or unsafe setting."""
    if not c["OIDC_ISSUER"] or not c["OIDC_CLIENT_ID"]:
        raise ConfigError("CALENDAR_OIDC_ISSUER and CALENDAR_OIDC_CLIENT_ID are required")
    if not c["OIDC_ALLOW_HTTP"]:
        for k in ("OIDC_ISSUER", "BASE_URL"):
            if not c[k].startswith("https://"):
                raise ConfigError(f"CALENDAR_{k} must be https")
        if not c["COOKIE_SECURE"]:
            raise ConfigError("CALENDAR_COOKIE_SECURE=0 only together with CALENDAR_OIDC_ALLOW_HTTP=1 (tests)")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", c["DAV_USER"]):
        raise ConfigError("CALENDAR_DAV_USER: the CalDAV user of the owner, lowercase (e.g. raoul)")
    if len(c["DAV_KEY"]) < 32:
        raise ConfigError("CALENDAR_DAV_KEY: the key of the backend in Radicale, 32 characters or more")
    if len(c["SESSION_KEY"]) < 32:
        raise ConfigError("CALENDAR_SESSION_KEY: 32 characters or more")
    if not 1 <= c["SESSION_DAYS"] <= 90:
        raise ConfigError("CALENDAR_SESSION_DAYS: 1 to 90")
    try:
        ZoneInfo(c["TIMEZONE"])
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError("CALENDAR_TIMEZONE: not a time zone name (e.g. Europe/Rome)")
