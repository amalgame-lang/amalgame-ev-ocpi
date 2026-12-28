#!/usr/bin/env python3
"""PostgreSQL store (examples/pg-store): registration, received tokens and
published objects survive a restart of the CPO.

  pg_test.py <cpo_port> <emsp_port> <pg_cpo binary>

The database comes from the environment (DATABASE_URL or PGHOST, PGUSER,
PGPASSWORD, PGDATABASE); the table ocpi_docs is emptied first.
"""
import os
import subprocess
import sys
import time
import uuid

import emsp_test as T
from emsp_test import check, http

PORT, EPORT, BIN = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
CPO = "http://127.0.0.1:%d" % PORT


def start(token_a, **extra):
    env = dict(os.environ, OCPI_PORT=str(PORT), OCPI_TOKEN_A=token_a, **extra)
    p = subprocess.Popen([BIN], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    end = time.time() + 20
    while time.time() < end:
        try:
            st, _, _ = http("GET", CPO + "/ocpi/versions")
            if st in (200, 401):
                return p
        except Exception:
            pass
        time.sleep(0.2)
    return p


def stop(p):
    p.terminate()
    try:
        out, _ = p.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
    return out


def main():
    subprocess.run(["psql", "-q", "-c", "DROP TABLE IF EXISTS ocpi_docs"], check=False)
    a = "PG-A-" + uuid.uuid4().hex
    p = start(a)
    v = "2.2.1"
    e = T.Emsp(EPORT, [v], "NL", "PGE")
    b = "B-" + uuid.uuid4().hex
    e.accept_tokens.add(b)
    e.my_token = b
    st, _, env = http("POST", CPO + "/ocpi/%s/credentials" % v, a, v, e.creds(b))
    check("[pg] registration", st == 200 and env["status_code"] == 1000, (st, env))
    c = env["data"]["token"] if env and env.get("data") else ""
    st, hd, env = http("GET", CPO + "/ocpi/%s/locations" % v, c, v)
    check("[pg] demo location from the store", st == 200 and env["data"][0]["id"] == "DEMO-1"
          and hd.get("X-Total-Count") == "1", (st, env))
    tok = e.token_obj("PG-1", True)
    st, _, env = http("PUT", CPO + "/ocpi/%s/tokens/NL/PGE/PG-1" % v, c, v, tok)
    check("[pg] PUT token", st == 200, (st, env))
    out = stop(p)
    check("[pg] parties loaded at start (0)", "parties loaded: 0" in out, out)

    p = start(a)
    st, _, env = http("GET", CPO + "/ocpi/%s/tokens/NL/PGE/PG-1" % v, c, v)
    check("[pg] token C and the token survive a restart", st == 200 and env["data"]["uid"] == "PG-1", (st, env))
    st, _, _ = http("GET", CPO + "/ocpi/versions", a, v)
    check("[pg] token A stays used after a restart", st == 401, st)
    st, hd, env = http("GET", CPO + "/ocpi/%s/locations" % v, c, v)
    check("[pg] no second demo location", st == 200 and hd.get("X-Total-Count") == "1", (st, dict(hd)))

    # a CDR pushed while the eMSP is down survives a restart of the CPO
    e.stop()
    out = stop(p)
    p = start(a, OCPI_DEMO_CDR_FOR="NL/PGE")
    time.sleep(1.0)
    out = stop(p)
    check("[pg] CDR push failed while the eMSP is down", "push failed" in out and "DEMO-CDR-1" in out, out)
    e.start()
    p = start(a)
    got = e.wait_for("POST", "/%s/cdrs" % v, timeout=8.0)
    check("[pg] CDR push loaded after the restart and delivered", got and got[0][3]["id"] == "DEMO-CDR-1", got)
    time.sleep(0.5)
    out = stop(p)
    check("[pg] outbox loaded: 1", "outbox loaded: 1" in out, out)
    p = start(a)
    time.sleep(0.5)
    check("[pg] delivered push removed from the store", "outbox loaded: 0" in stop(p) and len(e.received("POST", "/cdrs")) == 1,
          len(e.received("POST", "/cdrs")))
    p = start(a)
    st, _, env = http("DELETE", CPO + "/ocpi/%s/credentials" % v, c, v)
    check("[pg] unregister", st == 200, (st, env))
    out = stop(p)
    check("[pg] party loaded after the restart", "parties loaded: 1" in out, out)
    print("PASS: %d FAIL: %d" % (T.PASS, T.FAIL))
    sys.exit(0 if T.FAIL == 0 else 1)


main()
