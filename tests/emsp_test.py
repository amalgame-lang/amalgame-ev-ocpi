#!/usr/bin/env python3
"""Fake eMSPs against the test CPO (tests/cpo_server.am).

Standard library only. For each OCPI version (2.1.1, 2.2.1, 2.3.0) one
fake eMSP registers with the CPO (token A -> B -> C), pulls the paginated
Locations / Sessions / CDRs / Tariffs and checks their shape for the
version, pushes Tokens, sends Commands and receives their asynchronous
results, receives the CPO's pushes (EVSE status, Sessions, CDRs), answers
real-time authorization and token pulls, updates its credentials and
unregisters. A fourth eMSP is registered from the CPO's side. Error
cases: 401 bad token, unknown objects (404, 2003 / 2004), invalid
payloads (400, 2001), 405 on a second registration.

  emsp_test.py <cpo_port> <first_emsp_port>

Exit status 0 when every check passes.
"""

import base64
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CPO_PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18300
EMSP_PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 18311
CPO = "http://127.0.0.1:%d" % CPO_PORT
PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] " + name)
    else:
        FAIL += 1
        print("[FAIL] " + name + ("  -- " + str(detail)[:400] if detail != "" else ""))


def auth_header(version, token):
    if version == "2.1.1":
        return "Token " + token
    return "Token " + base64.b64encode(token.encode()).decode()


def http(method, url, token=None, version="2.2.1", body=None, raw_auth=None, headers=None):
    data = None
    h = {"Accept": "application/json"}
    if body is not None:
        data = (body if isinstance(body, str) else json.dumps(body)).encode()
        h["Content-Type"] = "application/json"
    if raw_auth is not None:
        h["Authorization"] = raw_auth
    elif token is not None:
        h["Authorization"] = auth_header(version, token)
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            status, hdrs, text = r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        status, hdrs, text = e.code, e.headers, e.read().decode()
    try:
        env = json.loads(text)
    except ValueError:
        env = None
    return status, hdrs, env


def admin(method, path, body=None):
    st, _, env = http(method, CPO + "/admin" + path, body=body)
    return env


# ── fake eMSP ─────────────────────────────────────────────────────────

class Emsp:
    def __init__(self, port, versions, cc, pid, token_a_for_cpo=None):
        self.port = port
        self.versions = versions
        self.version = versions[-1]
        self.cc, self.pid = cc, pid
        self.base = "http://127.0.0.1:%d/emsp" % port
        self.my_token = None          # the token the CPO must send us (B, or C when the CPO registered)
        self.accept_tokens = set()
        if token_a_for_cpo:
            self.accept_tokens.add(token_a_for_cpo)
        self.cpo_token = None         # the token we send the CPO
        self.cpo_version = None
        self.log = []                 # (method, path, headers, body)
        self.results = {}             # command callbacks: id -> body
        self.bad_auth = []
        self.tokens = []
        for i in range(5):
            self.tokens.append(self.token_obj("T-%d" % i, valid=True))
        self.lock = threading.Lock()
        emsp = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, status, code, data=None, extra=None):
                env = {"status_code": code, "status_message": "ok" if code == 1000 else "error",
                       "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                if data is not None:
                    env["data"] = data
                b = json.dumps(env).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(b)

            def handle_any(self, method):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n).decode() if n else ""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = None
                path = self.path
                with emsp.lock:
                    emsp.log.append((method, path, dict(self.headers), body))
                auth = self.headers.get("Authorization", "")
                ok = False
                for t in list(emsp.accept_tokens):
                    v = emsp.cpo_version or emsp.version
                    if auth == auth_header(v, t):
                        ok = True
                    elif path.endswith("/versions") or path.rstrip("/").split("?")[0] in [emsp.base_path() + "/" + x for x in emsp.versions] or "/credentials" in path:
                        # before the version is agreed both encodings are fine
                        if auth in (auth_header("2.1.1", t), auth_header("2.2.1", t)):
                            ok = True
                if not ok:
                    with emsp.lock:
                        emsp.bad_auth.append((method, path, auth))
                    return self.reply(401, 2000)
                return emsp.route(self, method, path, body)

            def do_GET(self):
                self.handle_any("GET")

            def do_POST(self):
                self.handle_any("POST")

            def do_PUT(self):
                self.handle_any("PUT")

            def do_PATCH(self):
                self.handle_any("PATCH")

            def do_DELETE(self):
                self.handle_any("DELETE")

        self.server = ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def base_path(self):
        return "/emsp"

    def token_obj(self, uid, valid):
        v = self.version
        t = {"uid": uid, "type": "RFID", "issuer": "Test eMSP", "valid": valid, "whitelist": "ALLOWED",
             "last_updated": "2026-12-20T10:00:00Z"}
        if v == "2.1.1":
            t["auth_id"] = "%s-%s-%s" % (self.cc, self.pid, uid)
        else:
            t.update({"country_code": self.cc, "party_id": self.pid, "contract_id": "%s-%s-%s" % (self.cc, self.pid, uid)})
        return t

    def endpoints(self, v):
        eps = []
        for ident, role in (("credentials", "RECEIVER"), ("locations", "RECEIVER"), ("sessions", "RECEIVER"),
                            ("cdrs", "RECEIVER"), ("tokens", "SENDER"), ("commands", "SENDER")):
            e = {"identifier": ident, "url": "%s/%s/%s" % (self.base, v, ident)}
            if v != "2.1.1":
                e["role"] = role
            eps.append(e)
        return eps

    def creds(self, token):
        v = self.cpo_version or self.version
        bd = {"name": "Fake eMSP %s" % self.pid}
        if v == "2.1.1":
            return {"token": token, "url": self.base + "/versions", "business_details": bd,
                    "party_id": self.pid, "country_code": self.cc}
        return {"token": token, "url": self.base + "/versions",
                "roles": [{"role": "EMSP", "business_details": bd, "party_id": self.pid, "country_code": self.cc}]}

    def route(self, h, method, path, body):
        p = path.split("?")[0]
        q = path.split("?")[1] if "?" in path else ""
        parts = p.strip("/").split("/")   # emsp, v, module, ...
        if p == "/emsp/versions":
            return h.reply(200, 1000, [{"version": v, "url": "%s/%s" % (self.base, v)} for v in self.versions])
        if len(parts) == 2 and parts[1] in self.versions:
            return h.reply(200, 1000, {"version": parts[1], "endpoints": self.endpoints(parts[1])})
        if len(parts) >= 3 and parts[0] == "cb":
            pass
        if parts[0] == "emsp" and len(parts) >= 3:
            v, mod = parts[1], parts[2]
            if mod == "cb":
                with self.lock:
                    self.results[parts[3]] = body
                return h.reply(200, 1000)
            if mod in ("locations", "sessions", "cdrs"):
                return h.reply(200, 1000)
            if mod == "tokens":
                if method == "GET" and len(parts) == 3:
                    params = dict(x.split("=", 1) for x in q.split("&") if "=" in x)
                    off, lim = int(params.get("offset", 0)), min(int(params.get("limit", 2)), 2)
                    page = self.tokens[off:off + lim]
                    extra = {"X-Total-Count": str(len(self.tokens)), "X-Limit": "2"}
                    if off + lim < len(self.tokens):
                        extra["Link"] = '<%s/%s/tokens?offset=%d&limit=%d>; rel="next"' % (self.base, v, off + lim, lim)
                    return h.reply(200, 1000, page, extra)
                if method == "POST" and len(parts) == 5 and parts[4] == "authorize":
                    uid = parts[3]
                    allowed = "ALLOWED" if uid == "OK-1" else "BLOCKED"
                    info = {"allowed": allowed}
                    if v != "2.1.1":
                        info["token"] = self.token_obj(uid, allowed == "ALLOWED")
                        info["authorization_reference"] = "AUTH-" + uid
                    if body:
                        info["location"] = body
                    return h.reply(200, 1000, info)
            if mod == "credentials":
                if method in ("POST", "PUT"):
                    # the CPO registers with us: fetch its versions with its token
                    tok = body["token"]
                    st, _, env = http("GET", body["url"], tok, v)
                    if st != 200 or env is None or env.get("status_code") != 1000:
                        return h.reply(200, 3001)
                    url = [x["url"] for x in env["data"] if x["version"] == v][0]
                    st, _, env = http("GET", url, tok, v)
                    if st != 200 or env.get("status_code") != 1000:
                        return h.reply(200, 3001)
                    self.cpo_version = v
                    self.cpo_token = tok
                    new = "C-" + uuid.uuid4().hex
                    with self.lock:
                        self.accept_tokens = {new}
                    self.my_token = new
                    return h.reply(200, 1000, self.creds(new))
                if method == "DELETE":
                    with self.lock:
                        self.accept_tokens = set()
                    self.unregistered = True
                    return h.reply(200, 1000)
        return h.reply(404, 2000)

    def received(self, method, needle):
        with self.lock:
            return [x for x in self.log if x[0] == method and needle in x[1]]

    def wait_for(self, method, needle, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            r = self.received(method, needle)
            if r:
                return r
            time.sleep(0.05)
        return []


# ── per-version scenario (the eMSP registers with the CPO) ─────────────

def items_all(url, token, v):
    """Follow Link headers; returns (items, pages, first headers)."""
    out, pages, first = [], 0, None
    while url and pages < 50:
        st, hd, env = http("GET", url, token, v)
        if st != 200 or not env or env.get("status_code") != 1000:
            return None, pages, (st, env)
        if first is None:
            first = hd
        out.extend(env["data"])
        pages += 1
        link = hd.get("Link") or ""
        url = link[link.index("<") + 1:link.index(">")] if 'rel="next"' in link else None
    return out, pages, first


def scenario(v, idx, token_a):
    tag = "[%s] " % v
    e = Emsp(EMSP_PORT + idx, [v], "NL", "EM%d" % idx)
    vers = CPO + "/ocpi/versions"

    # versions / details, token A
    st, _, env = http("GET", vers, "WRONG-TOKEN", v)
    check(tag + "GET versions with a bad token -> 401", st == 401 and env and env.get("status_code") == 2000, (st, env))
    st, _, env = http("GET", vers, raw_auth=None)
    check(tag + "GET versions without Authorization -> 401", st == 401, st)
    st, hd, env = http("GET", vers, token_a, v, headers={"X-Request-ID": "req-1", "X-Correlation-ID": "corr-1"})
    check(tag + "GET versions with token A", st == 200 and env["status_code"] == 1000
          and sorted(x["version"] for x in env["data"]) == ["2.1.1", "2.2.1", "2.3.0"], (st, env))
    check(tag + "envelope has a timestamp", env and "timestamp" in env and env["timestamp"].endswith("Z"), env)
    check(tag + "X-Request-ID / X-Correlation-ID echoed", hd.get("X-Request-ID") == "req-1" and hd.get("X-Correlation-ID") == "corr-1",
          dict(hd))
    st, _, env = http("GET", CPO + "/ocpi/" + v, token_a, v)
    eps = env["data"]["endpoints"] if env and env.get("data") else []
    ids = sorted(x["identifier"] for x in eps)
    check(tag + "details list the modules", ids == ["cdrs", "commands", "credentials", "locations", "sessions", "tariffs", "tokens"], ids)
    if v == "2.1.1":
        check(tag + "2.1.1 endpoints have no role", all("role" not in x for x in eps), eps)
    else:
        roles = {x["identifier"]: x.get("role") for x in eps}
        check(tag + "endpoint roles", roles.get("locations") == "SENDER" and roles.get("tokens") == "RECEIVER"
              and roles.get("commands") == "RECEIVER", roles)
    st, _, env = http("GET", CPO + "/ocpi/9.9", token_a, v)
    check(tag + "unsupported version -> 404 / 3002", st == 404 and env["status_code"] == 3002, (st, env))

    # credentials: token B to the CPO, token C back
    token_b = "B-" + uuid.uuid4().hex
    e.accept_tokens.add(token_b)
    e.my_token = token_b
    bad = e.creds(token_b)
    bad.pop("url")
    st, _, env = http("POST", CPO + "/ocpi/%s/credentials" % v, token_a, v, bad)
    check(tag + "POST credentials without url -> 400 / 2001", st == 400 and env["status_code"] == 2001, (st, env))
    st, _, env = http("POST", CPO + "/ocpi/%s/credentials" % v, token_a, v, e.creds(token_b))
    ok = st == 200 and env and env["status_code"] == 1000
    check(tag + "POST credentials (registration)", ok, (st, env))
    if not ok:
        return e
    data = env["data"]
    token_c = data["token"]
    if v == "2.1.1":
        check(tag + "2.1.1 credentials are flat", data.get("party_id") == "AMA" and data.get("country_code") == "FR"
              and "roles" not in data and data["business_details"]["name"], data)
    else:
        check(tag + "credentials roles", data["roles"][0]["role"] == "CPO" and data["roles"][0]["party_id"] == "AMA", data)
    check(tag + "CPO fetched our versions with token B", any(x[1] == "/emsp/versions" for x in e.log), [x[1] for x in e.log])
    check(tag + "CPO encodes token B for " + v, not e.bad_auth, e.bad_auth)
    e.cpo_token = token_c
    e.cpo_version = v
    st, _, env = http("GET", vers, token_a, v)
    check(tag + "token A no longer accepted", st == 401, st)
    st, _, env = http("POST", CPO + "/ocpi/%s/credentials" % v, token_c, v, e.creds(token_b))
    check(tag + "second POST credentials -> 405", st == 405, (st, env))
    st, _, env = http("GET", CPO + "/ocpi/%s/credentials" % v, token_c, v)
    check(tag + "GET credentials with token C", st == 200 and env["data"]["token"] == token_c, (st, env))
    if v != "2.1.1":
        st, _, env = http("GET", vers, raw_auth="Token " + token_c)
        check(tag + "clear (non-base64) token accepted too", st == 200, st)

    # Locations: pagination, shape
    url = CPO + "/ocpi/%s/locations" % v
    items, pages, hd = items_all(url, token_c, v)
    check(tag + "locations: 7 in 3 pages", items is not None and len(items) == 7 and pages == 3, (len(items or []), pages, hd))
    if items:
        check(tag + "X-Total-Count / X-Limit", hd.get("X-Total-Count") == "7" and hd.get("X-Limit") == "3", dict(hd))
        l0 = items[0]
        c0 = l0["evses"][0]["connectors"][0]
        if v == "2.1.1":
            check(tag + "2.1.1 location shape", l0.get("type") == "PARKING_LOT" and "country_code" not in l0
                  and c0.get("voltage") == 230 and c0.get("amperage") == 32 and c0.get("tariff_id") == "TARIFF-1"
                  and "max_voltage" not in c0, l0)
        elif v == "2.2.1":
            check(tag + "2.2.1 location shape", l0.get("country_code") == "FR" and c0.get("max_voltage") == 230
                  and c0.get("tariff_ids") == ["TARIFF-1"] and "help_phone" not in l0, l0)
        else:
            check(tag + "2.3.0 location shape (help_phone)", l0.get("help_phone") == "+33100000000"
                  and c0.get("max_voltage") == 230, l0)
    # (LOC-2..4 change during the earlier scenarios: LOC-5 and LOC-6 keep
    # their seeded last_updated, 2026-12-06 and 2026-12-07)
    st, hd, env = http("GET", url + "?date_from=2026-12-06T00:00:00Z&date_to=2026-12-08T00:00:00Z", token_c, v)
    check(tag + "date_from / date_to", st == 200 and [x["id"] for x in env["data"]] == ["LOC-5", "LOC-6"]
          and hd.get("X-Total-Count") == "2", (st, env and [x.get("id") for x in env.get("data", [])]))
    st, hd, env = http("GET", url + "?offset=6&limit=3", token_c, v)
    check(tag + "last page has no Link", st == 200 and len(env["data"]) == 1 and not hd.get("Link"), dict(hd))
    st, _, env = http("GET", url + "?limit=abc", token_c, v)
    check(tag + "bad limit -> 400 / 2001", st == 400 and env["status_code"] == 2001, (st, env))
    st, _, env = http("GET", url + "?date_from=yesterday", token_c, v)
    check(tag + "bad date_from -> 400 / 2001", st == 400 and env["status_code"] == 2001, (st, env))
    st, _, env = http("GET", url + "/LOC-1", token_c, v)
    check(tag + "GET one location", st == 200 and env["data"]["id"] == "LOC-1", (st, env))
    st, _, env = http("GET", url + "/LOC-1/EVSE-1-1", token_c, v)
    check(tag + "GET one EVSE", st == 200 and env["data"]["uid"] == "EVSE-1-1", (st, env))
    st, _, env = http("GET", url + "/LOC-1/EVSE-1-1/1", token_c, v)
    check(tag + "GET one connector", st == 200 and env["data"]["id"] == "1"
          and ("voltage" if v == "2.1.1" else "max_voltage") in env["data"], (st, env))
    st, _, env = http("GET", url + "/NOPE", token_c, v)
    check(tag + "unknown location -> 404 / 2003", st == 404 and env["status_code"] == 2003, (st, env))
    st, _, env = http("GET", url + "/LOC-1/NOPE", token_c, v)
    check(tag + "unknown EVSE -> 404 / 2003", st == 404 and env["status_code"] == 2003, (st, env))
    st, _, env = http("GET", url, "WRONG", v)
    check(tag + "locations with a bad token -> 401", st == 401, st)

    # Sessions, CDRs, Tariffs
    # 5 seeded + one per earlier scenario (pushed by the admin route)
    ns, nc = 5 + idx - 1, 4 + idx - 1
    items, pages, hd = items_all(CPO + "/ocpi/%s/sessions" % v, token_c, v)
    check(tag + "sessions: %d in %d pages" % (ns, (ns + 2) // 3), items is not None and len(items) == ns
          and pages == (ns + 2) // 3, (len(items or []), pages))
    if items:
        s0 = items[0]
        if v == "2.1.1":
            check(tag + "2.1.1 session shape", "start_datetime" in s0 and s0.get("auth_id") == "NL-EMS-CU-S-1"
                  and s0["location"]["id"] == "LOC-1" and len(s0["location"]["evses"]) == 1
                  and s0.get("total_cost") == 0.38 and "cdr_token" not in s0, s0)
        elif v == "2.2.1":
            check(tag + "2.2.1 session shape", s0.get("start_date_time") and s0["cdr_token"]["uid"] == "U-S-1"
                  and s0["total_cost"] == {"excl_vat": 0.38, "incl_vat": 0.45}, s0)
        else:
            check(tag + "2.3.0 session prices (before_taxes, taxes)", s0["total_cost"].get("before_taxes") == 0.38
                  and abs(s0["total_cost"]["taxes"][0]["amount"] - 0.07) < 1e-9 and "excl_vat" not in s0["total_cost"], s0)
    items, pages, hd = items_all(CPO + "/ocpi/%s/cdrs" % v, token_c, v)
    check(tag + "cdrs: %d in %d pages" % (nc, (nc + 2) // 3), items is not None and len(items) == nc
          and pages == (nc + 2) // 3, (len(items or []), pages))
    if items:
        c0 = items[0]
        if v == "2.1.1":
            check(tag + "2.1.1 CDR shape", "stop_date_time" in c0 and c0.get("total_cost") == 3.13
                  and c0["location"]["evses"][0]["uid"] == "EVSE-1-1" and c0.get("auth_id"), c0)
        elif v == "2.2.1":
            check(tag + "2.2.1 CDR shape", c0.get("end_date_time") and c0["cdr_location"]["id"] == "LOC-1"
                  and c0["total_cost"]["excl_vat"] == 3.13, c0)
        else:
            check(tag + "2.3.0 CDR prices", c0["total_cost"].get("before_taxes") == 3.13, c0)
    items, pages, hd = items_all(CPO + "/ocpi/%s/tariffs" % v, token_c, v)
    check(tag + "tariffs: 2", items is not None and len(items) == 2, items)
    if items:
        t0 = items[0]
        if v == "2.3.0":
            check(tag + "2.3.0 tariff (tax_included, PriceLimit)", t0.get("tax_included") == "NO"
                  and t0["min_price"] == {"before_taxes": 1.0, "after_taxes": 1.2}, t0)
        elif v == "2.2.1":
            check(tag + "2.2.1 tariff", t0["min_price"] == {"excl_vat": 1.0, "incl_vat": 1.2} and "tax_included" not in t0, t0)
        else:
            check(tag + "2.1.1 tariff (no country_code, no min_price)", "country_code" not in t0 and "min_price" not in t0
                  and t0["elements"][0]["price_components"][0]["price"] == 0.25, t0)

    # Tokens (we push to the CPO's receiver)
    turl = CPO + "/ocpi/%s/tokens/NL/EM%d" % (v, idx)
    tok = e.token_obj("RFID-1", True)
    st, _, env = http("PUT", turl + "/RFID-1", token_c, v, tok)
    check(tag + "PUT token", st == 200 and env["status_code"] == 1000, (st, env))
    st, _, env = http("GET", turl + "/RFID-1", token_c, v)
    got = env.get("data") if env else None
    check(tag + "GET token back", st == 200 and got and got["uid"] == "RFID-1" and got["valid"] is True
          and (got.get("auth_id") if v == "2.1.1" else got.get("contract_id")) == "NL-EM%d-RFID-1" % idx, (st, env))
    st, _, env = http("PATCH", turl + "/RFID-1", token_c, v, {"valid": False, "last_updated": "2026-12-21T10:00:00Z"})
    check(tag + "PATCH token", st == 200 and env["status_code"] == 1000, (st, env))
    st, _, env = http("GET", turl + "/RFID-1", token_c, v)
    check(tag + "PATCH applied", st == 200 and env["data"]["valid"] is False, (st, env))
    st, _, env = http("PATCH", turl + "/RFID-1", token_c, v, {"valid": True})
    check(tag + "PATCH without last_updated -> 400 / 2001", st == 400 and env["status_code"] == 2001, (st, env))
    st, _, env = http("PATCH", turl + "/NOPE", token_c, v, {"valid": True, "last_updated": "2026-12-21T10:00:00Z"})
    check(tag + "PATCH unknown token -> 404", st == 404, (st, env))
    bad = dict(tok)
    bad.pop("issuer")
    st, _, env = http("PUT", turl + "/RFID-1", token_c, v, bad)
    check(tag + "PUT token without issuer -> 400 / 2001", st == 400 and env["status_code"] == 2001, (st, env))
    bad = dict(tok, whitelist="SOMETIMES")
    st, _, env = http("PUT", turl + "/RFID-1", token_c, v, bad)
    check(tag + "PUT token with a bad enum -> 400 / 2001", st == 400 and env["status_code"] == 2001, (st, env))
    bad = dict(tok, valid="yes")
    st, _, env = http("PUT", turl + "/RFID-1", token_c, v, bad)
    check(tag + "PUT token with a wrong type -> 400 / 2001", st == 400 and env["status_code"] == 2001, (st, env))
    st, _, env = http("PUT", turl + "/OTHER", token_c, v, tok)
    check(tag + "PUT token with another uid -> 400 / 2001", st == 400 and env["status_code"] == 2001, (st, env))
    st, _, env = http("PUT", turl + "/RFID-1", token_c, v, "{not json")
    check(tag + "PUT invalid JSON -> 400 / 2001", st == 400 and env["status_code"] == 2001, (st, env))
    st, _, env = http("GET", turl + "/NOPE", token_c, v)
    code = 2000 if v == "2.1.1" else 2004
    check(tag + "unknown token -> 404 / %d" % code, st == 404 and env["status_code"] == code, (st, env))

    # Commands with asynchronous results
    curl = CPO + "/ocpi/%s/commands/" % v

    def send(cmd, body):
        cid = uuid.uuid4().hex[:12]
        body = dict(body, response_url="%s/%s/cb/%s" % (e.base, v, cid))
        st, _, env = http("POST", curl + cmd, token_c, v, body)
        return cid, st, env

    def result(cid, timeout=5.0):
        end = time.time() + timeout
        while time.time() < end:
            with e.lock:
                if cid in e.results:
                    return e.results[cid]
            time.sleep(0.05)
        return None

    cid, st, env = send("START_SESSION", {"token": tok, "location_id": "LOC-1", "evse_uid": "EVSE-1-1"})
    ok = st == 200 and env["data"]["result"] == "ACCEPTED"
    if v != "2.1.1":
        ok = ok and env["data"].get("timeout") == 30
    check(tag + "START_SESSION accepted", ok, (st, env))
    r = result(cid)
    check(tag + "START_SESSION async result", r is not None and r.get("result") == "ACCEPTED", r)
    if v != "2.1.1" and r:
        check(tag + "CommandResult message", r.get("message", [{}])[0].get("text") == "done by the test CPO", r)
    cid, st, env = send("STOP_SESSION", {"session_id": "S-1"})
    check(tag + "STOP_SESSION accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
    check(tag + "STOP_SESSION async result", (result(cid) or {}).get("result") == "ACCEPTED")
    cid, st, env = send("STOP_SESSION", {"session_id": "S-NOPE"})
    check(tag + "STOP_SESSION unknown session -> REJECTED", st == 200 and env["data"]["result"] == "REJECTED", (st, env))
    rid = 7 if v == "2.1.1" else "R-7"
    cid, st, env = send("RESERVE_NOW", {"token": tok, "expiry_date": "2026-12-31T10:00:00Z", "reservation_id": rid,
                                        "location_id": "LOC-2", "evse_uid": "EVSE-2-1"})
    check(tag + "RESERVE_NOW accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
    check(tag + "RESERVE_NOW async result", (result(cid) or {}).get("result") == "ACCEPTED")
    cid, st, env = send("CANCEL_RESERVATION", {"reservation_id": "R-7"})
    if v == "2.1.1":
        check(tag + "CANCEL_RESERVATION is not in 2.1.1 -> NOT_SUPPORTED", st == 200 and env["data"]["result"] == "NOT_SUPPORTED", (st, env))
    else:
        check(tag + "CANCEL_RESERVATION accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
        check(tag + "CANCEL_RESERVATION async result", (result(cid) or {}).get("result") == "ACCEPTED")
    cid, st, env = send("UNLOCK_CONNECTOR", {"location_id": "LOC-1", "evse_uid": "EVSE-1-1", "connector_id": "1"})
    check(tag + "UNLOCK_CONNECTOR accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
    want = "REJECTED" if v == "2.1.1" else "FAILED"
    check(tag + "UNLOCK_CONNECTOR async result " + want, (result(cid) or {}).get("result") == want)
    cid, st, env = send("START_SESSION", {"token": tok, "location_id": "LOC-NOPE"})
    check(tag + "START_SESSION unknown location -> 404 / 2003", st == 404 and env["status_code"] == 2003, (st, env))
    cid, st, env = send("START_SESSION", {"location_id": "LOC-1"})
    check(tag + "START_SESSION without token -> 400 / 2001", st == 400 and env["status_code"] == 2001, (st, env))
    cid, st, env = send("FLY_TO_MOON", {})
    check(tag + "unknown command -> NOT_SUPPORTED", st == 200 and env["data"]["result"] == "NOT_SUPPORTED", (st, env))

    # pushes from the CPO
    loc, evse = "LOC-%d" % (idx + 1), "EVSE-%d-1" % (idx + 1)
    r = admin("POST", "/evse?loc=%s&evse=%s&status=CHARGING" % (loc, evse))
    check(tag + "EVSE status change accepted", r and r.get("error") == "", r)
    got = e.wait_for("PATCH", "/locations/FR/AMA/%s/%s" % (loc, evse))
    check(tag + "EVSE status pushed (PATCH)", got and got[0][3] == {"status": "CHARGING", "last_updated": got[0][3].get("last_updated")}, got)
    if got:
        hd = got[0][2]
        check(tag + "push uses token C encoding", hd.get("Authorization") == auth_header(v, e.my_token), hd.get("Authorization"))
        check(tag + "push has X-Request-ID", bool(hd.get("X-Request-ID")), hd)
        if v != "2.1.1":
            check(tag + "push routing headers", hd.get("X-Correlation-ID") and hd.get("OCPI-from-country-code") == "FR"
                  and hd.get("OCPI-from-party-id") == "AMA" and hd.get("OCPI-to-country-code") == "NL"
                  and hd.get("OCPI-to-party-id") == "EM%d" % idx, hd)
    st, _, env = http("GET", CPO + "/ocpi/%s/locations/%s/%s" % (v, loc, evse), token_c, v)
    check(tag + "EVSE status visible on GET", st == 200 and env["data"]["status"] == "CHARGING", env)
    sid = "S-NEW-%d" % idx
    admin("POST", "/new-session?id=%s&cc=NL&pid=EM%d" % (sid, idx))
    got = e.wait_for("PUT", "/sessions/FR/AMA/" + sid)
    if v == "2.1.1":
        ok = got and "start_datetime" in got[0][3] and got[0][3]["location"]["id"] == "LOC-1"
    elif v == "2.2.1":
        ok = got and got[0][3]["cdr_token"]["party_id"] == "EM%d" % idx and "excl_vat" in got[0][3]["total_cost"]
    else:
        ok = got and "before_taxes" in got[0][3]["total_cost"]
    check(tag + "session pushed (PUT) in the %s shape" % v, ok, got and got[0][3])
    admin("POST", "/new-cdr?id=CDR-NEW-%d&cc=NL&pid=EM%d" % (idx, idx))
    got = e.wait_for("POST", "/%s/cdrs" % v)
    check(tag + "CDR pushed (POST)", got and got[0][3]["id"] == "CDR-NEW-%d" % idx
          and ("stop_date_time" in got[0][3] if v == "2.1.1" else "end_date_time" in got[0][3]), got and got[0][3])
    others = [x for x in e.log if "/sessions/" in x[1] and sid not in x[1]]
    check(tag + "sessions of other eMSPs not pushed here", not others, [x[1] for x in others])

    # real-time authorization and token pull (the CPO calls us)
    r = admin("POST", "/authorize?cc=NL&pid=EM%d&uid=OK-1&type=RFID" % idx)
    check(tag + "real-time authorization ALLOWED", r and r.get("allowed") == "ALLOWED", r)
    got = e.received("POST", "/tokens/OK-1/authorize")
    check(tag + "authorize request carries LocationReferences", got and got[0][3].get("location_id") == "LOC-1"
          and ("?type=RFID" in got[0][1]) == (v != "2.1.1"), got and (got[0][1], got[0][3]))
    r = admin("POST", "/authorize?cc=NL&pid=EM%d&uid=BAD&type=RFID" % idx)
    check(tag + "real-time authorization BLOCKED", r and r.get("allowed") == "BLOCKED", r)
    r = admin("POST", "/pull?cc=NL&pid=EM%d" % idx)
    check(tag + "pull tokens: 5 over 3 pages", r and r.get("count") == 5 and len(e.received("GET", "/tokens")) == 3, (r, len(e.received("GET", "/tokens"))))
    r = admin("GET", "/token?cc=NL&pid=EM%d&uid=T-3&type=RFID" % idx)
    check(tag + "pulled token stored", r and r.get("uid") == "T-3" and r.get("contract_id") == "NL-EM%d-T-3" % idx, r)
    check(tag + "no bad Authorization from the CPO", not e.bad_auth, e.bad_auth)

    # credentials update (PUT) and unregister (DELETE), from our side
    admin("POST", "/flush")
    token_b2 = "B2-" + uuid.uuid4().hex
    e.accept_tokens = {token_b2}
    e.my_token = token_b2
    st, _, env = http("PUT", CPO + "/ocpi/%s/credentials" % v, token_c, v, e.creds(token_b2))
    check(tag + "PUT credentials (update)", st == 200 and env["status_code"] == 1000 and env["data"]["token"] != token_c, (st, env))
    token_c2 = env["data"]["token"] if env and env.get("data") else ""
    st, _, _ = http("GET", CPO + "/ocpi/%s/locations" % v, token_c, v)
    check(tag + "old token C refused after update", st == 401, st)
    st, _, _ = http("GET", CPO + "/ocpi/%s/locations" % v, token_c2, v)
    check(tag + "new token C works", st == 200, st)
    admin("POST", "/evse?loc=%s&evse=%s&status=AVAILABLE" % (loc, evse))
    admin("POST", "/flush")
    got = e.received("PATCH", "/locations/FR/AMA/%s/%s" % (loc, evse))
    check(tag + "pushes use the new token B", len(got) >= 2 and got[-1][2].get("Authorization") == auth_header(v, token_b2), got and got[-1][2].get("Authorization"))
    e.cpo_token = token_c2
    return e


def cpo_initiated(idx):
    """The CPO registers with an eMSP that offers 2.1.1 and 2.2.1."""
    tag = "[cpo->emsp] "
    a = "A-" + uuid.uuid4().hex
    e = Emsp(EMSP_PORT + idx, ["2.1.1", "2.2.1"], "DE", "EM%d" % idx, token_a_for_cpo=a)
    r = admin("POST", "/register", {"url": e.base + "/versions", "token": a})
    check(tag + "CPO registers with the eMSP", r and r.get("error") == "", r)
    check(tag + "2.2.1 chosen (newest common version)", e.cpo_version == "2.2.1", e.cpo_version)
    got = e.received("POST", "/2.2.1/credentials")
    check(tag + "credentials POSTed with token A", got and got[0][2].get("Authorization") == auth_header("2.2.1", a), got and got[0][2])
    token_b = e.cpo_token
    st, _, env = http("GET", CPO + "/ocpi/2.2.1/locations?limit=2", token_b, "2.2.1")
    check(tag + "eMSP uses token B on the CPO", st == 200 and len(env["data"]) == 2, (st, env))
    r = admin("POST", "/evse?loc=LOC-7&evse=EVSE-7-1&status=OUTOFORDER")
    got = e.wait_for("PATCH", "/locations/FR/AMA/LOC-7/EVSE-7-1")
    check(tag + "push to the eMSP with its token C", got and got[0][2].get("Authorization") == auth_header("2.2.1", e.my_token), got and got[0][2])
    old_c = e.my_token
    r = admin("POST", "/update?cc=DE&pid=EM%d" % idx)
    check(tag + "credentials update from the CPO (PUT)", r and r.get("error") == "" and e.my_token != old_c, r)
    st, _, _ = http("GET", CPO + "/ocpi/2.2.1/locations", token_b, "2.2.1")
    check(tag + "old token B refused after update", st == 401, st)
    st, _, _ = http("GET", CPO + "/ocpi/2.2.1/locations", e.cpo_token, "2.2.1")
    check(tag + "new token B works", st == 200, st)
    r = admin("POST", "/unregister?cc=DE&pid=EM%d" % idx)
    check(tag + "unregister from the CPO (DELETE)", r and r.get("error") == "" and getattr(e, "unregistered", False), r)
    st, _, _ = http("GET", CPO + "/ocpi/2.2.1/locations", e.cpo_token, "2.2.1")
    check(tag + "token refused after unregister", st == 401, st)
    return e


def main():
    # wait for the CPO
    end = time.time() + 30
    while time.time() < end:
        try:
            st, _, _ = http("GET", CPO + "/admin/stats")
            if st == 200:
                break
        except Exception:
            pass
        time.sleep(0.2)
    emsps = []
    for i, (v, a) in enumerate((("2.1.1", "TOKEN-A-1"), ("2.2.1", "TOKEN-A-2"), ("2.3.0", "TOKEN-A-3"))):
        emsps.append(scenario(v, i + 1, a))
    cpo_initiated(4)

    # unregister the 2.2.1 eMSP (DELETE with its token)
    e = emsps[1]
    st, _, env = http("DELETE", CPO + "/ocpi/2.2.1/credentials", e.cpo_token, "2.2.1")
    check("[2.2.1] DELETE credentials (unregister)", st == 200 and env["status_code"] == 1000, (st, env))
    st, _, _ = http("GET", CPO + "/ocpi/2.2.1/locations", e.cpo_token, "2.2.1")
    check("[2.2.1] token refused after DELETE", st == 401, st)
    st, _, env = http("DELETE", CPO + "/ocpi/2.2.1/credentials", "TOKEN-A-4", "2.2.1")
    check("DELETE credentials before registering -> 405", st == 405, (st, env))

    r = admin("POST", "/flush")
    s = admin("GET", "/stats")
    check("outbox drained", r and r.get("idle") is True, r)
    check("no failed pushes", s and s.get("pushes_failed") == 0, s)
    check("2 parties still registered", s and s.get("parties") == 2, s)
    check("no command left pending", s and s.get("pending_commands") == 0, s)
    print("PASS: %d FAIL: %d" % (PASS, FAIL))
    sys.exit(0 if FAIL == 0 else 1)


if __name__ == "__main__":
    main()
