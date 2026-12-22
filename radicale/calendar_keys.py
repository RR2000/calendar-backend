"""Authentication plugin of Radicale for calendar.raoulrondinella.dev: one app password (key) per device.

Radicale config: ``[auth] type = calendar_keys``. The keys file (``CALENDAR_KEYS_FILE``, default
``/run/calendar/keys``) has one line per key::

    <user> <device> <sha256 of the key, 64 hex digits>

It is written by the deploy of the house (ferraglia, ``scripts/deploy.sh calendar``) from the vault: the keys
themselves never reach this container, only their hashes. A login is the user name and the key of one device (the
backend of the web page has a key of its own, device ``backend``). The file is read again whenever it changes, so a
device whose key was removed is refused from the next request on. Mount the folder, not the file: a file replaced by a
rename would stay the old one inside a single-file bind mount.

The keys are 32 or more random characters, so a plain SHA-256 is enough (as for API tokens: nothing to stretch). A
refused login waits one second (constant from the start of the check) and is logged without the password; a good one
is logged once an hour per device, not at every request of a syncing phone.
"""
import hashlib
import hmac
import os
import re
import threading
import time

from radicale import auth
from radicale.log import logger

USER = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
DEVICE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
DIGEST = re.compile(r"^[0-9a-f]{64}$")
FAIL_SECONDS = 1.0
SEEN_SECONDS = 3600
MIN_KEY, MAX_KEY = 20, 256


def parse(text):
    """{user: [(device, digest), ...]} and the number of lines that are not valid (never fatal: they are skipped)."""
    keys, bad = {}, 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 3 or not USER.match(parts[0]) or not DEVICE.match(parts[1]) or not DIGEST.match(parts[2]):
            bad += 1
            continue
        keys.setdefault(parts[0], []).append((parts[1], parts[2]))
    return keys, bad


class Auth(auth.BaseAuth):
    def __init__(self, configuration):
        super().__init__(configuration)
        self._keys_path = os.environ.get("CALENDAR_KEYS_FILE", "/run/calendar/keys")
        self._keys_lock = threading.Lock()
        self._keys_stamp = None
        self._keys = {}
        self._seen = {}
        logger.info("calendar_keys: keys file %s", self._keys_path)

    def _current_keys(self):
        try:
            st = os.stat(self._keys_path)
            stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            stamp = None
        with self._keys_lock:
            if stamp == self._keys_stamp:
                return self._keys
            keys, bad = {}, 0
            if stamp is not None:
                try:
                    with open(self._keys_path, encoding="utf-8") as f:
                        keys, bad = parse(f.read(1_000_000))
                except (OSError, UnicodeDecodeError) as e:
                    logger.error("calendar_keys: cannot read %s: %s", self._keys_path, type(e).__name__)
            n = sum(len(v) for v in keys.values())
            logger.info("calendar_keys: %d key(s) for %d user(s)%s", n, len(keys),
                        f", {bad} line(s) not valid and skipped" if bad else "")
            self._keys, self._keys_stamp = keys, stamp
            return keys

    def _login(self, login, password):
        start = time.monotonic()
        if USER.match(login or "") and MIN_KEY <= len(password or "") <= MAX_KEY:
            digest = hashlib.sha256(password.encode()).hexdigest()
            match = ""
            for device, wanted in self._current_keys().get(login, []):
                # every key of the user is compared, so the time does not tell which one matched
                if hmac.compare_digest(wanted, digest):
                    match = device
            if match:
                now = time.monotonic()
                if now - self._seen.get((login, match), -SEEN_SECONDS) >= SEEN_SECONDS:
                    self._seen[(login, match)] = now
                    logger.info("calendar_keys: %s signed in with the key of %s", login, match)
                return login
        logger.warning("calendar_keys: login refused for %r", login if USER.match(login or "") else "?")
        time.sleep(max(0.0, FAIL_SECONDS - (time.monotonic() - start)))
        return ""
