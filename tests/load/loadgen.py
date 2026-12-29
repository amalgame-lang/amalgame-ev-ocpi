#!/usr/bin/env python3
"""OCPI load generator: N fake eMSPs against a CPO (standard library only).

    loadgen.py <cpo_port> <receiver_port> <emsps> <seconds> [options]

    --pid PID          CPO process to sample (RSS, CPU) from /proc
    --status-rate R    EVSE status changes per second made by the CPO during
                       the steady phase (POST /admin/status, tests/load/cpo_load);
                       each is PATCHed to every eMSP
    --think MS         pause between two requests of an eMSP (default 0:
                       closed loop, as fast as the CPO answers)
    --procs P          client processes (default min(emsps, 6))
    --sample S         seconds between two samples (default 1; RSS timeline)
    --no-sync          skip the full Locations sync phase

Every eMSP registers with the CPO (credentials handshake, token A
LOAD-A-<n>, OCPI 2.2.1), then:

1. sync: all eMSPs pull the whole Locations list at once, following the
   Link headers (time per eMSP);
2. steady, for <seconds>: each eMSP loops over GET a page of Locations (at
   a random offset), of Sessions, of CDRs, and PUT a Token (from a set of
   1 000 per eMSP, so the store does not grow), over one keep-alive
   connection per eMSP, while the CPO pushes EVSE status changes.

A single HTTP server (this process) is the eMSPs' side: versions, version
details, and the Locations / Sessions / CDRs receivers for the CPO's pushes.
Prints a summary and one JSON line (prefixed "RESULT ").
"""
import argparse
import base64
import http.client
import json
import multiprocessing as mp
import os
import random
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

V = "2.2.1"


def auth(token):
    return "Token " + base64.b64encode(token.encode()).decode()


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def pid_of(i):
    return "E%02d" % i if i < 100 else "E%d" % i


# ── the eMSPs' side: one HTTP server for all of them ──────────────────

class Received:
    def __init__(self):
        self.lock = threading.Lock()
        self.count = {}          # (method, module) -> n
        self.first = None
        self.last = None

    def add(self, method, module):
        t = time.time()
        with self.lock:
            k = (method, module)
            self.count[k] = self.count.get(k, 0) + 1
            if self.first is None:
                self.first = t
            self.last = t


def receiver(port):
    rec = Received()
    base = "http://127.0.0.1:%d" % port

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def reply(self, data=None, code=1000):
            env = {"status_code": code, "status_message": "ok", "timestamp": now_iso()}
            if data is not None:
                env["data"] = data
            b = json.dumps(env).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def any(self, method):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            parts = self.path.split("?")[0].strip("/").split("/")   # e<n>, version, module, ...
            if len(parts) == 2 and parts[1] == "versions":
                return self.reply([{"version": V, "url": "%s/%s/%s" % (base, parts[0], V)}])
            if len(parts) == 2 and parts[1] == V:
                eps = [{"identifier": m, "role": r, "url": "%s/%s/%s/%s" % (base, parts[0], V, m)}
                       for m, r in (("credentials", "RECEIVER"), ("locations", "RECEIVER"),
                                    ("sessions", "RECEIVER"), ("cdrs", "RECEIVER"))]
                return self.reply({"version": V, "endpoints": eps})
            if len(parts) >= 3:
                rec.add(method, parts[2])
            return self.reply()

        def do_GET(self):
            self.any("GET")

        def do_POST(self):
            self.any("POST")

        def do_PUT(self):
            self.any("PUT")

        def do_PATCH(self):
            self.any("PATCH")

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return rec, base


# ── HTTP client with one keep-alive connection ─────────────────────────

class Client:
    def __init__(self, port, token):
        self.port = port
        self.h = {"Authorization": auth(token), "Accept": "application/json",
                  "Content-Type": "application/json"}
        self.conn = None
        self.reconnects = 0

    def request(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        for attempt in (0, 1):
            if self.conn is None:
                self.conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
            try:
                self.conn.request(method, path, body=data, headers=self.h)
                r = self.conn.getresponse()
                text = r.read()
                if r.getheader("Connection", "").lower() == "close":
                    self.conn.close()
                    self.conn = None
                return r.status, r, text
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError,
                    http.client.CannotSendRequest):
                # the server closed an idle keep-alive connection: one retry
                self.conn.close()
                self.conn = None
                self.reconnects += 1
                if attempt == 1:
                    raise
        return 0, None, b""


def register(cpo_port, rbase, i):
    token_b = "B-%d-%s" % (i, os.urandom(8).hex())
    body = {"token": token_b, "url": "%s/e%d/versions" % (rbase, i),
            "roles": [{"role": "EMSP", "party_id": pid_of(i), "country_code": "NL",
                       "business_details": {"name": "Load eMSP %d" % i}}]}
    c = Client(cpo_port, "LOAD-A-%d" % i)
    st, _, text = c.request("POST", "/ocpi/%s/credentials" % V, body)
    env = json.loads(text)
    if st != 200 or env.get("status_code") != 1000:
        raise SystemExit("registration of eMSP %d failed: %s %s" % (i, st, text[:200]))
    return env["data"]["token"]


# ── workers (in client processes) ─────────────────────────────────────

def pct(xs, p):
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p / 100.0 * len(xs)))]


def sync_one(cpo_port, i, token, out):
    c = Client(cpo_port, token)
    t0 = time.time()
    url = "/ocpi/%s/locations" % V
    pages = items = errors = 0
    lat = []
    while url:
        t = time.time()
        try:
            st, r, text = c.request("GET", url)
        except Exception:
            errors += 1
            break
        lat.append(time.time() - t)
        if st != 200:
            errors += 1
            break
        env = json.loads(text)
        items += len(env.get("data") or [])
        pages += 1
        link = r.getheader("Link") or ""
        url = None
        if 'rel="next"' in link:
            u = urllib.parse.urlsplit(link[link.index("<") + 1:link.index(">")])
            url = u.path + "?" + u.query
    out.append({"emsp": i, "seconds": time.time() - t0, "pages": pages, "items": items,
                "errors": errors, "lat": lat})


def steady_one(cpo_port, i, token, seconds, think, totals, out):
    c = Client(cpo_port, token)
    rnd = random.Random(i)
    lat = {"locations": [], "sessions": [], "cdrs": [], "token_put": []}
    errors = {k: 0 for k in lat}
    end = time.time() + seconds
    k = 0
    while time.time() < end:
        op = ("locations", "sessions", "cdrs", "token_put")[k % 4]
        k += 1
        if op == "token_put":
            uid = "T%d-%03d" % (i, rnd.randrange(1000))
            path = "/ocpi/%s/tokens/NL/%s/%s?type=RFID" % (V, pid_of(i), uid)
            body = {"country_code": "NL", "party_id": pid_of(i), "uid": uid, "type": "RFID",
                    "contract_id": "NL-%s-%s" % (pid_of(i), uid), "issuer": "Load", "valid": True,
                    "whitelist": "ALLOWED", "last_updated": now_iso()}
            method = "PUT"
        else:
            body = None
            method = "GET"
            n = totals.get(op, 0)
            off = rnd.randrange(n) if n > 0 else 0
            path = "/ocpi/%s/%s?offset=%d" % (V, op, off)
        t = time.time()
        try:
            st, _, text = c.request(method, path, body)
            ok = st == 200 and json.loads(text).get("status_code") == 1000
        except Exception:
            ok = False
        if ok:
            lat[op].append(time.time() - t)
        else:
            errors[op] += 1
        if think > 0:
            time.sleep(think / 1000.0)
    out.append({"emsp": i, "lat": lat, "errors": errors, "reconnects": c.reconnects})


def proc_main(job):
    kind, cpo_port, emsps, seconds, think, totals = job
    out = []
    ths = []
    for i, token in emsps:
        if kind == "sync":
            th = threading.Thread(target=sync_one, args=(cpo_port, i, token, out))
        else:
            th = threading.Thread(target=steady_one, args=(cpo_port, i, token, seconds, think, totals, out))
        ths.append(th)
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    return out


# ── sampling the CPO process ──────────────────────────────────────────

def rss_kb(pid):
    try:
        with open("/proc/%d/status" % pid) as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0


def cpu_s(pid):
    try:
        with open("/proc/%d/stat" % pid) as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    except OSError:
        return 0.0


def admin(port, method, path):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    c.request(method, path)
    r = c.getresponse()
    text = r.read()
    c.close()
    return json.loads(text)


class Sampler:
    def __init__(self, pid, period):
        self.pid, self.period = pid, period
        self.samples = []         # (t, rss_kb, cpu_s)
        self.stop = False
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while not self.stop:
            if self.pid:
                self.samples.append((time.time(), rss_kb(self.pid), cpu_s(self.pid)))
            time.sleep(self.period)

    def window(self, t0, t1):
        return [s for s in self.samples if t0 <= s[0] <= t1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cpo_port", type=int)
    ap.add_argument("receiver_port", type=int)
    ap.add_argument("emsps", type=int)
    ap.add_argument("seconds", type=float)
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--status-rate", type=int, default=0)
    ap.add_argument("--think", type=float, default=0.0)
    ap.add_argument("--procs", type=int, default=0)
    ap.add_argument("--sample", type=float, default=1.0)
    ap.add_argument("--no-sync", action="store_true")
    a = ap.parse_args()
    procs = a.procs or min(a.emsps, 6)

    rec, rbase = receiver(a.receiver_port)
    sampler = Sampler(a.pid, a.sample)
    t_reg = time.time()
    tokens = [(i, register(a.cpo_port, rbase, i)) for i in range(1, a.emsps + 1)]
    reg_s = time.time() - t_reg
    c0 = Client(a.cpo_port, tokens[0][1])
    totals = {}
    for m in ("locations", "sessions", "cdrs"):
        st, r, _ = c0.request("GET", "/ocpi/%s/%s?limit=1" % (V, m))
        totals[m] = int(r.getheader("X-Total-Count") or 0)
    x_limit = int(r.getheader("X-Limit") or 0)
    groups = [tokens[k::procs] for k in range(procs) if tokens[k::procs]]
    result = {"emsps": a.emsps, "procs": len(groups), "totals": totals, "x_limit": x_limit,
              "registration_s": round(reg_s, 2), "loadavg_start": os.getloadavg()}

    with mp.Pool(len(groups)) as pool:
        if not a.no_sync:
            t0 = time.time()
            res = [x for part in pool.map(proc_main, [("sync", a.cpo_port, g, 0, 0, totals) for g in groups]) for x in part]
            t1 = time.time()
            lat = [y for x in res for y in x["lat"]]
            w = sampler.window(t0, t1 + a.sample)
            result["sync"] = {
                "wall_s": round(t1 - t0, 2),
                "per_emsp_s_max": round(max(x["seconds"] for x in res), 2),
                "pages": sum(x["pages"] for x in res), "items": sum(x["items"] for x in res),
                "errors": sum(x["errors"] for x in res),
                "page_req_s": round(len(lat) / (t1 - t0), 1),
                "page_p50_ms": round(pct(lat, 50) * 1000, 1), "page_p99_ms": round(pct(lat, 99) * 1000, 1),
                "rss_max_mb": round(max([s[1] for s in w] or [0]) / 1024.0, 1),
            }
        if a.status_rate:
            admin(a.cpo_port, "POST", "/admin/status?rate=%d" % a.status_rate)
        stats0 = admin(a.cpo_port, "GET", "/admin/stats")
        n_patch0 = rec.count.get(("PATCH", "locations"), 0)
        t0 = time.time()
        res = [x for part in pool.map(proc_main, [("steady", a.cpo_port, g, a.seconds, a.think, totals) for g in groups])
               for x in part]
        t1 = time.time()
        if a.status_rate:
            admin(a.cpo_port, "POST", "/admin/status?rate=0")
        stats1 = admin(a.cpo_port, "GET", "/admin/stats")
    n_patch1 = rec.count.get(("PATCH", "locations"), 0)
    # let the outbox drain
    t_drain = time.time()
    while admin(a.cpo_port, "GET", "/admin/stats")["outbox"] > 0 and time.time() - t_drain < 600:
        time.sleep(0.5)
    drain_s = time.time() - t_drain
    stats2 = admin(a.cpo_port, "GET", "/admin/stats")
    sampler.stop = True

    dur = t1 - t0
    steady = {"seconds": round(dur, 1)}
    all_lat = []
    for op in ("locations", "sessions", "cdrs", "token_put"):
        lat = [y for x in res for y in x["lat"][op]]
        all_lat += lat
        steady[op] = {"n": len(lat), "req_s": round(len(lat) / dur, 1),
                      "p50_ms": round(pct(lat, 50) * 1000, 1), "p99_ms": round(pct(lat, 99) * 1000, 1),
                      "max_ms": round(max(lat or [0]) * 1000, 1),
                      "errors": sum(x["errors"][op] for x in res)}
    steady["total_req_s"] = round(len(all_lat) / dur, 1)
    steady["p50_ms"] = round(pct(all_lat, 50) * 1000, 1)
    steady["p99_ms"] = round(pct(all_lat, 99) * 1000, 1)
    steady["errors"] = sum(steady[op]["errors"] for op in ("locations", "sessions", "cdrs", "token_put"))
    steady["reconnects"] = sum(x["reconnects"] for x in res)
    w = sampler.window(t0, t1)
    if len(w) >= 2:
        steady["cpu_pct"] = round(100.0 * (w[-1][2] - w[0][2]) / (w[-1][0] - w[0][0]), 1)
        steady["rss_mb_start"] = round(w[0][1] / 1024.0, 1)
        steady["rss_mb_end"] = round(w[-1][1] / 1024.0, 1)
        steady["rss_mb_max"] = round(max(s[1] for s in w) / 1024.0, 1)
        # RSS timeline, about 20 points
        step = max(1, len(w) // 20)
        steady["rss_timeline_mb"] = [(round(s[0] - t0), round(s[1] / 1024.0, 1)) for s in w[::step]]
    result["steady"] = steady
    result["pushes"] = {
        "status_changes": stats1["status_changes"] - stats0["status_changes"],
        "status_failures": stats1["status_failures"],
        "patch_received_during": n_patch1 - n_patch0,
        "patch_received_s": round((n_patch1 - n_patch0) / dur, 1),
        "outbox_at_end": stats1["outbox"],
        "drain_s": round(drain_s, 1),
        "pushes_sent": stats2["pushes_sent"], "pushes_failed": stats2["pushes_failed"],
        "last_push_error": stats2["last_push_error"],
    }
    result["loadavg_end"] = os.getloadavg()
    print(json.dumps(result, indent=1))
    print("RESULT " + json.dumps(result))


if __name__ == "__main__":
    main()
