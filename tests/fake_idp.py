"""A fake Zitadel for the tests: discovery, authorize, token (public client with PKCE), userinfo, end_session and the
introspection of API tokens (Basic auth of the API application). Real HTTP on 127.0.0.1, because the app calls it
server to server.

    idp = FakeIdp().start()
    idp.next_user = {"sub": "1", "email": "a@example.invalid", "email_verified": True, "name": "A"}
    location = idp.authorize(url)   # what a browser would get back: the redirect to the app's callback
    idp.api_tokens["tok"] = {"active": True, "sub": "1", "aud": ["999"], ...}
"""
import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API_CLIENT = ("api-client", "api-s3cret")


def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class FakeIdp:
    def __init__(self, client_id="calendar"):
        self.client_id = client_id
        self.next_user = None
        self.codes = {}
        self.tokens = {}
        self.api_tokens = {}
        self.introspections = 0
        self.down = False
        self.srv = None

    @property
    def issuer(self):
        return f"http://127.0.0.1:{self.srv.server_address[1]}"

    def start(self):
        idp = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send_json(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                q = dict(urllib.parse.parse_qsl(u.query))
                if u.path == "/.well-known/openid-configuration":
                    i = idp.issuer
                    return self.send_json(200, {"issuer": i, "authorization_endpoint": i + "/authorize",
                                                "token_endpoint": i + "/token", "userinfo_endpoint": i + "/userinfo",
                                                "end_session_endpoint": i + "/end_session",
                                                "introspection_endpoint": i + "/oauth/v2/introspect"})
                if u.path == "/authorize":
                    if q.get("client_id") != idp.client_id or q.get("code_challenge_method") != "S256":
                        return self.send_json(400, {"error": "invalid_request"})
                    code = secrets.token_urlsafe(16)
                    idp.codes[code] = {"q": q, "user": idp.next_user}
                    loc = q["redirect_uri"] + "?" + urllib.parse.urlencode({"code": code, "state": q["state"]})
                    self.send_response(302)
                    self.send_header("Location", loc)
                    self.end_headers()
                    return None
                if u.path == "/userinfo":
                    user = idp.tokens.get(self.headers.get("Authorization", "").removeprefix("Bearer "))
                    if not user:
                        return self.send_json(401, {"error": "invalid_token"})
                    return self.send_json(200, user)
                return self.send_json(404, {})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                form = dict(urllib.parse.parse_qsl(self.rfile.read(n).decode()))
                if self.path == "/oauth/v2/introspect":
                    want = "Basic " + base64.b64encode(f"{API_CLIENT[0]}:{API_CLIENT[1]}".encode()).decode()
                    if self.headers.get("Authorization") != want:
                        return self.send_json(401, {"error": "invalid_client"})
                    idp.introspections += 1
                    return self.send_json(200, idp.api_tokens.get(form.get("token"), {"active": False}))
                if self.path != "/token":
                    return self.send_json(404, {})
                c = idp.codes.pop(form.get("code"), None)
                if not c or form.get("client_id") != idp.client_id or form.get("redirect_uri") != c["q"]["redirect_uri"]:
                    return self.send_json(400, {"error": "invalid_grant"})
                if b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest()) != c["q"]["code_challenge"]:
                    return self.send_json(400, {"error": "invalid_grant", "error_description": "pkce"})
                access = secrets.token_urlsafe(16)
                idp.tokens[access] = c["user"]
                claims = {"iss": idp.issuer, "aud": [idp.client_id], "sub": c["user"]["sub"],
                          "exp": int(time.time()) + 300, "iat": int(time.time()), "nonce": c["q"]["nonce"]}
                id_token = ".".join([b64(b'{"alg":"RS256"}'), b64(json.dumps(claims).encode()), b64(b"sig")])
                return self.send_json(200, {"access_token": access, "id_token": id_token, "token_type": "Bearer"})

        class Server(ThreadingHTTPServer):
            daemon_threads = True

        self.srv = Server(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.srv.shutdown()

    def authorize(self, url):
        """Follows the authorize URL like a browser would; returns the Location back to the app."""
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        try:
            urllib.request.build_opener(NoRedirect).open(url)
        except urllib.error.HTTPError as e:
            if e.code == 302:
                return e.headers["Location"]
            raise
        raise AssertionError("no redirect from authorize")
