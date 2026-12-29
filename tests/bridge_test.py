#!/usr/bin/env python3
"""examples/bridge: OCPP 1.6, 2.0.1 and 2.1 stations and an OCPI 2.2.1 eMSP around the
bridge (standard library only).

  bridge_test.py <ocpi_port> <emsp_port> <ocpp_port> [bridge_station]

The 1.6 station is written here; the 2.0.1 and 2.1 ones are the ev-ocpp
StationSim driven through tests/bridge_station.am (when its binary is given).

The bridge runs with OCPI_TOKEN_A=BRIDGE-A.
"""
import asyncio
import base64
import json
import os
import struct
import subprocess
import sys
import threading
import time
import uuid

import emsp_test as T
from emsp_test import check, http

OCPI, EPORT, OCPP = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
STATION = sys.argv[4] if len(sys.argv) > 4 else None
CPO = "http://127.0.0.1:%d" % OCPI
V = "2.2.1"


def frame(op, data):
    m = os.urandom(4)
    n = len(data)
    if n < 126:
        h = bytes([0x80 | op, 0x80 | n])
    else:
        h = bytes([0x80 | op, 0x80 | 126]) + struct.pack(">H", n)
    return h + m + bytes(b ^ m[i % 4] for i, b in enumerate(data))


class Station:
    """OCPP 1.6 station: answers every CSMS call with Accepted (or with
    replies[action])."""

    def __init__(self, sid):
        self.sid = sid
        self.seq = 0
        self.waiting = {}
        self.calls = []
        self.replies = {}

    async def connect(self):
        self.r, self.w = await asyncio.open_connection("127.0.0.1", OCPP)
        key = base64.b64encode(os.urandom(16)).decode()
        self.w.write(("GET /ocpp/%s HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: ocpp1.6\r\n\r\n"
                      % (self.sid, key)).encode())
        head = await self.r.readuntil(b"\r\n\r\n")
        asyncio.ensure_future(self.reader())
        return int(head.split(b" ")[1])

    async def reader(self):
        while True:
            try:
                h = await self.r.readexactly(2)
            except Exception:
                return
            op, n = h[0] & 0x0F, h[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", await self.r.readexactly(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", await self.r.readexactly(8))[0]
            d = await self.r.readexactly(n)
            if op == 9:
                self.w.write(frame(0xA, d))
            if op != 1:
                continue
            j = json.loads(d.decode())
            if j[0] == 2:
                self.calls.append((j[2], j[3]))
                self.w.write(frame(1, json.dumps([3, j[1], self.replies.get(j[2], {"status": "Accepted"})]).encode()))
            elif j[1] in self.waiting:
                self.waiting.pop(j[1]).set_result(j)

    async def call(self, action, payload):
        self.seq += 1
        mid = "m%d" % self.seq
        fut = asyncio.get_event_loop().create_future()
        self.waiting[mid] = fut
        self.w.write(frame(1, json.dumps([2, mid, action, payload]).encode()))
        try:
            return await asyncio.wait_for(fut, 5)
        except asyncio.TimeoutError:
            return None

    async def wait_call(self, action, timeout=5.0, nth=1):
        end = time.time() + timeout
        while time.time() < end:
            got = [p for a, p in self.calls if a == action]
            if len(got) >= nth:
                return got[nth - 1]
            await asyncio.sleep(0.05)
        return None


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


async def scenario():
    e = T.Emsp(EPORT, [V], "NL", "BRG")
    b = "B-" + uuid.uuid4().hex
    e.accept_tokens.add(b)
    e.my_token = b
    st, _, env = http("POST", CPO + "/ocpi/%s/credentials" % V, "BRIDGE-A", V, e.creds(b))
    check("[bridge] eMSP registers", st == 200 and env["status_code"] == 1000, (st, env))
    c = env["data"]["token"]
    e.cpo_token, e.cpo_version = c, V
    st, _, env = http("PUT", CPO + "/ocpi/%s/tokens/NL/BRG/TAG1" % V, c, V, e.token_obj("TAG1", True))
    check("[bridge] eMSP pushes token TAG1", st == 200, (st, env))

    s = Station("CP1")
    check("[bridge] station connects (1.6)", await s.connect() == 101)
    r = await s.call("BootNotification", {"chargePointVendor": "T", "chargePointModel": "B"})
    check("[bridge] boot accepted", r and r[2]["status"] == "Accepted", r)
    r = await s.call("StatusNotification", {"connectorId": 1, "errorCode": "NoError", "status": "Available"})
    got = e.wait_for("PUT", "/locations/FR/AMA/LOC-CP1")
    check("[bridge] first status -> Location pushed (PUT)", got and got[0][3]["evses"][0]["uid"] == "CP1-1"
          and got[0][3]["evses"][0]["status"] == "AVAILABLE", got and got[0][3])
    await s.call("StatusNotification", {"connectorId": 1, "errorCode": "NoError", "status": "Charging"})
    got = e.wait_for("PATCH", "/locations/FR/AMA/LOC-CP1/CP1-1")
    check("[bridge] status change -> EVSE PATCH CHARGING", got and got[0][3]["status"] == "CHARGING", got)
    st, _, env = http("GET", CPO + "/ocpi/%s/locations/LOC-CP1/CP1-1" % V, c, V)
    check("[bridge] EVSE status on OCPI GET", st == 200 and env["data"]["status"] == "CHARGING", env)
    r = await s.call("Authorize", {"idTag": "TAG1"})
    check("[bridge] Authorize of an eMSP token -> Accepted", r and r[2]["idTagInfo"]["status"] == "Accepted", r)
    r = await s.call("Authorize", {"idTag": "NOPE"})
    check("[bridge] unknown token -> Invalid", r and r[2]["idTagInfo"]["status"] == "Invalid", r)
    r = await s.call("StartTransaction", {"connectorId": 1, "idTag": "TAG1", "meterStart": 1000, "timestamp": now()})
    tx = r[2]["transactionId"] if r else 0
    got = e.wait_for("PUT", "/sessions/FR/AMA/CP1-%d" % tx)
    check("[bridge] StartTransaction -> Session ACTIVE pushed to the token's eMSP", got and got[0][3]["status"] == "ACTIVE"
          and got[0][3]["cdr_token"]["contract_id"] == "NL-BRG-TAG1", got and got[0][3])
    await s.call("MeterValues", {"connectorId": 1, "transactionId": tx, "meterValue": [
        {"timestamp": now(), "sampledValue": [{"value": "6500"}]}]})
    end = time.time() + 5
    kwh = None
    while time.time() < end:
        got = e.received("PUT", "/sessions/FR/AMA/CP1-%d" % tx)
        if got and got[-1][3]["kwh"] == 5.5:
            kwh = 5.5
            break
        time.sleep(0.05)
    check("[bridge] MeterValues -> Session kwh (register - meterStart)", kwh == 5.5)
    await profiles_and_reservations(e, s, c, tx)

    # OCPI command -> OCPP call -> async result
    cid = uuid.uuid4().hex[:8]
    st, _, env = http("POST", CPO + "/ocpi/%s/commands/STOP_SESSION" % V, c, V,
                      {"response_url": "%s/%s/cb/%s" % (e.base, V, cid), "session_id": "CP1-%d" % tx})
    check("[bridge] STOP_SESSION accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
    p = await s.wait_call("RemoteStopTransaction")
    check("[bridge] station gets RemoteStopTransaction", p == {"transactionId": tx}, p)
    end = time.time() + 5
    while time.time() < end and cid not in e.results:
        await asyncio.sleep(0.05)
    check("[bridge] CommandResult ACCEPTED from the station's answer", e.results.get(cid, {}).get("result") == "ACCEPTED", e.results)
    r = await s.call("StopTransaction", {"transactionId": tx, "meterStop": 12000, "timestamp": now(), "idTag": "TAG1"})
    got = e.wait_for("POST", "/%s/cdrs" % V)
    check("[bridge] StopTransaction -> CDR pushed, energy meterStop - meterStart", got and got[0][3]["id"] == "CDR-CP1-%d" % tx
          and got[0][3]["total_energy"] == 11.0, got and got[0][3])
    end = time.time() + 5
    done = False
    while time.time() < end and not done:
        got = e.received("PUT", "/sessions/FR/AMA/CP1-%d" % tx)
        done = bool(got) and got[-1][3]["status"] == "COMPLETED"
        await asyncio.sleep(0.05)
    check("[bridge] Session COMPLETED", done)
    cid = uuid.uuid4().hex[:8]
    st, _, env = http("POST", CPO + "/ocpi/%s/commands/START_SESSION" % V, c, V,
                      {"response_url": "%s/%s/cb/%s" % (e.base, V, cid), "token": e.token_obj("TAG1", True),
                       "location_id": "LOC-CP1", "evse_uid": "CP1-1"})
    check("[bridge] START_SESSION accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
    p = await s.wait_call("RemoteStartTransaction")
    check("[bridge] station gets RemoteStartTransaction(TAG1, 1)", p == {"connectorId": 1, "idTag": "TAG1"}, p)
    cid2 = uuid.uuid4().hex[:8]
    st, _, env = http("POST", CPO + "/ocpi/%s/commands/UNLOCK_CONNECTOR" % V, c, V,
                      {"response_url": "%s/%s/cb/%s" % (e.base, V, cid2), "location_id": "LOC-CP2",
                       "evse_uid": "CP2-1", "connector_id": "1"})
    check("[bridge] command for an unknown location -> 404 / 2003", st == 404 and env["status_code"] == 2003, (st, env))
    return e, c


# ── OCPP 2.0.1 / 2.1 stations (ev-ocpp StationSim, tests/bridge_station.am) ──

class Sim:
    """A StationSim driven line by line (tests/bridge_station.am)."""

    def __init__(self, exe):
        self.p = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)

    def cmd(self, line, timeout=20):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        end = time.time() + timeout
        while time.time() < end:
            out = self.p.stdout.readline()
            if out == "":
                return None
            out = out.strip()
            if out.startswith("{"):
                return json.loads(out)
        return None

    def call(self, action, payload):
        return self.cmd("call %s %s" % (action, json.dumps(payload, separators=(",", ":"))))

    def pump_until(self, action, timeout=5.0):
        end = time.time() + timeout
        seen = []
        while time.time() < end:
            r = self.cmd("pump 200")
            seen.extend((r or {}).get("received", []))
            for a, p in seen:
                if a == action:
                    return p
        return None

    def close(self):
        try:
            self.p.stdin.write("quit\n")
            self.p.stdin.flush()
            self.p.wait(5)
        except Exception:
            self.p.kill()


def wait_put(e, needle, pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        got = e.received("PUT", needle)
        if got and pred(got[-1][3]):
            return got[-1][3]
        time.sleep(0.05)
    got = e.received("PUT", needle)
    return got[-1][3] if got else None


def wait_cdr(e, session_id, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        for x in e.received("POST", "/%s/cdrs" % V):
            if x[3] and x[3].get("session_id") == session_id:
                return x[3]
        time.sleep(0.05)
    return None


SESSIONS = "/sessions/FR/AMA/"


def session_ids(e):
    return {x[1].split(SESSIONS, 1)[1] for x in e.received("PUT", SESSIONS)}


def wait_new_session(e, before, timeout=5.0):
    """The id and last body of a Session pushed for the first time after `before`."""
    end = time.time() + timeout
    while time.time() < end:
        new = session_ids(e) - before
        if new:
            sid = sorted(new)[0]
            return sid, e.received("PUT", SESSIONS + sid)[-1][3]
        time.sleep(0.05)
    return None, None


def wait_result(e, cid, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end and cid not in e.results:
        time.sleep(0.05)
    return e.results.get(cid, {}).get("result")


def command(e, c, kind, body):
    cid = uuid.uuid4().hex[:8]
    body = dict(body, response_url="%s/%s/cb/%s" % (e.base, V, cid))
    st, _, env = http("POST", CPO + "/ocpi/%s/commands/%s" % (V, kind), c, V, body)
    return cid, st == 200 and env and env["data"]["result"] == "ACCEPTED", env


def tx_event(ev, trigger, seq, tx, evse=None, token=None, meter=None, remote=None):
    p = {"eventType": ev, "timestamp": now(), "triggerReason": trigger, "seqNo": seq,
         "transactionInfo": {"transactionId": tx}}
    if ev == "Ended":
        p["transactionInfo"]["stoppedReason"] = "Remote" if trigger == "RemoteStop" else "Local"
    if remote is not None:
        p["transactionInfo"]["remoteStartId"] = remote
    if evse is not None:
        p["evse"] = {"id": evse, "connectorId": 1}
    if token is not None:
        p["idToken"] = {"idToken": token[0], "type": token[1]}
    if meter is not None:
        p["meterValue"] = [{"timestamp": now(), "sampledValue": meter}]
    return p


def scenario2(exe, ver, sid, e, c):
    tag = "[bridge %s] " % ver
    s = Sim(exe)
    r = s.cmd("connect %s %s %d" % (sid, ver, OCPP))
    check(tag + "station connects (StationSim)", r and r["ok"] and r["version"] == ver, r)
    r = s.call("BootNotification", {"reason": "PowerUp", "chargingStation": {"model": "Sim", "vendorName": "Amalgame"}})
    check(tag + "boot accepted", r and r["ok"] and r["payload"]["status"] == "Accepted", r)
    loc, evse = "LOC-" + sid, sid + "-1"
    s.call("StatusNotification", {"timestamp": now(), "connectorStatus": "Available", "evseId": 1, "connectorId": 1})
    got = e.wait_for("PUT", "/locations/FR/AMA/" + loc)
    check(tag + "StatusNotification -> Location PUT, EVSE AVAILABLE", got and got[0][3]["evses"][0]["uid"] == evse
          and got[0][3]["evses"][0]["status"] == "AVAILABLE", got and got[0][3])
    s.call("StatusNotification", {"timestamp": now(), "connectorStatus": "Occupied", "evseId": 1, "connectorId": 1})
    got = e.wait_for("PATCH", "/locations/FR/AMA/%s/%s" % (loc, evse))
    check(tag + "Occupied -> EVSE PATCH CHARGING", got and got[-1][3]["status"] == "CHARGING", got)
    r = s.call("Authorize", {"idToken": {"idToken": "TAG1", "type": "ISO14443"}})
    check(tag + "Authorize of an eMSP token -> Accepted", r and r["ok"] and r["payload"]["idTokenInfo"]["status"] == "Accepted", r)
    r = s.call("Authorize", {"idToken": {"idToken": "NOPE", "type": "ISO14443"}})
    check(tag + "unknown token -> Invalid", r and r["ok"] and r["payload"]["idTokenInfo"]["status"] == "Invalid", r)

    # local session: cable plugged in first, token afterwards, UUID transaction id
    # ("<station>-<uuid>" is longer than the 36 characters of an OCPI id)
    tx = str(uuid.uuid4())
    wh = lambda v: [{"value": v, "measurand": "Energy.Active.Import.Register", "context": "Sample.Periodic"}]
    before = session_ids(e)
    r = s.call("TransactionEvent", tx_event("Started", "CablePluggedIn", 0, tx, evse=1, meter=wh(1000.0)))
    check(tag + "Started without a token accepted", r and r["ok"], r)
    time.sleep(0.3)
    check(tag + "no Session before a token is known", session_ids(e) == before)
    r = s.call("TransactionEvent", tx_event("Updated", "Authorized", 1, tx, token=("TAG1", "ISO14443")))
    check(tag + "TransactionEvent with a token -> idTokenInfo Accepted",
          r and r["ok"] and r["payload"].get("idTokenInfo", {}).get("status") == "Accepted", r)
    sess, got = wait_new_session(e, before)
    check(tag + "Session ACTIVE pushed once authorized (EVSE of the Started event, token's eMSP)",
          got and got["status"] == "ACTIVE" and got["evse_uid"] == evse and got["cdr_token"]["contract_id"] == "NL-BRG-TAG1"
          and got["kwh"] == 0 and got["auth_method"] == "WHITELIST", got)
    check(tag + "session id: a UUID of 36 characters", sess and len(sess) == 36 and sess != tx, sess)
    sess = sess or "none"
    meter = [{"value": 3.5, "measurand": "Energy.Active.Import.Register", "unitOfMeasure": {"unit": "kWh"}},
             {"value": 7000.0, "measurand": "Power.Active.Import", "unitOfMeasure": {"unit": "W"}},
             {"value": 1.2, "measurand": "Energy.Active.Import.Register", "phase": "L1", "unitOfMeasure": {"unit": "kWh"}}]
    s.call("TransactionEvent", tx_event("Updated", "MeterValuePeriodic", 2, tx, meter=meter))
    got = wait_put(e, "/sessions/FR/AMA/" + sess, lambda b: b["kwh"] == 2.5)
    check(tag + "Updated (kWh register, other measurands ignored) -> Session kwh 2.5", got and got["kwh"] == 2.5, got)
    s.call("TransactionEvent", tx_event("Updated", "ChargingStateChanged", 3, tx))
    time.sleep(0.2)
    got = e.received("PUT", "/sessions/FR/AMA/" + sess)
    check(tag + "Updated without meter values keeps kwh", got and got[-1][3]["kwh"] == 2.5, got and got[-1][3])

    # charging profiles on the session with a UUID id: found through the
    # bridge's transaction, never by splitting the id
    purl = CPO + "/ocpi/%s/chargingprofiles/%s" % (V, sess)
    cid = uuid.uuid4().hex[:8]
    u = "%s/%s/cb/%s" % (e.base, V, cid)
    st, _, env = http("PUT", purl, c, V, {"response_url": u, "charging_profile": {
        "charging_rate_unit": "W", "charging_profile_period": [{"start_period": 0, "limit": 7400.0}]}})
    check(tag + "SetChargingProfile on a UUID session accepted", st == 200 and env and env["data"]["result"] == "ACCEPTED", (st, env))
    p = s.pump_until("SetChargingProfile")
    prof = (p or {}).get("chargingProfile", {})
    sch = (prof.get("chargingSchedule") or [{}])[0]
    check(tag + "station gets SetChargingProfile(evseId 1, TxProfile, transactionId = the UUID)",
          p and p.get("evseId") == 1 and prof.get("transactionId") == tx and prof.get("chargingProfilePurpose") == "TxProfile"
          and isinstance(prof.get("id"), int) and sch.get("id") == prof.get("id") and sch.get("chargingRateUnit") == "W"
          and sch.get("chargingSchedulePeriod") == [{"startPeriod": 0, "limit": 7400.0}], p)
    check(tag + "ChargingProfileResult ACCEPTED", wait_result(e, cid) == "ACCEPTED", e.results.get(cid))
    s.cmd("answer GetCompositeSchedule " + json.dumps({"status": "Accepted", "schedule": {
        "evseId": 1, "duration": 600, "scheduleStart": now(), "chargingRateUnit": "W",
        "chargingSchedulePeriod": [{"startPeriod": 0, "limit": 7400.0}]}}, separators=(",", ":")))
    cid = uuid.uuid4().hex[:8]
    u = "%s/%s/cb/%s" % (e.base, V, cid)
    st, _, env = http("GET", purl + "?duration=600&response_url=" + T.urllib.parse.quote(u, safe=""), c, V)
    p = s.pump_until("GetCompositeSchedule")
    check(tag + "GET ActiveChargingProfile -> GetCompositeSchedule(evseId 1)", p == {"duration": 600, "evseId": 1}, p)
    end = time.time() + 5
    while time.time() < end and cid not in e.results:
        time.sleep(0.05)
    r = e.results.get(cid) or {}
    check(tag + "2.x composite schedule -> ActiveChargingProfile", r.get("result") == "ACCEPTED"
          and r.get("profile", {}).get("charging_profile", {}).get("charging_profile_period") == [{"start_period": 0, "limit": 7400.0}], r)
    cid = uuid.uuid4().hex[:8]
    u = "%s/%s/cb/%s" % (e.base, V, cid)
    http("DELETE", purl + "?response_url=" + T.urllib.parse.quote(u, safe=""), c, V)
    p = s.pump_until("ClearChargingProfile")
    check(tag + "ClearProfile -> ClearChargingProfile(chargingProfileId)", p and isinstance(p.get("chargingProfileId"), int), p)
    check(tag + "ClearProfileResult ACCEPTED", wait_result(e, cid) == "ACCEPTED", e.results.get(cid))
    # a reservation
    cid, ok, env = command(e, c, "RESERVE_NOW", {"token": e.token_obj("TAG1", True), "expiry_date": "2026-12-31T10:00:00Z",
                                                 "reservation_id": "R-" + sid, "location_id": loc, "evse_uid": evse})
    p = s.pump_until("ReserveNow")
    check(tag + "RESERVE_NOW -> ReserveNow(id, expiryDateTime, idToken, evseId)", p and isinstance(p.get("id"), int)
          and p.get("expiryDateTime") == "2026-12-31T10:00:00Z" and p.get("idToken", {}).get("idToken") == "TAG1"
          and p.get("evseId") == 1, p)
    check(tag + "reservation CommandResult ACCEPTED", wait_result(e, cid) == "ACCEPTED", e.results.get(cid))
    cid, ok, env = command(e, c, "STOP_SESSION", {"session_id": sess})
    check(tag + "STOP_SESSION (UUID transaction id) accepted", ok, env)
    p = s.pump_until("RequestStopTransaction")
    check(tag + "station gets RequestStopTransaction(transactionId)", p == {"transactionId": tx}, p)
    check(tag + "CommandResult ACCEPTED", wait_result(e, cid) == "ACCEPTED", e.results.get(cid))
    meter = [{"value": 7.5, "measurand": "Energy.Active.Import.Register", "unitOfMeasure": {"unit": "Wh", "multiplier": 3}}]
    r = s.call("TransactionEvent", tx_event("Ended", "RemoteStop", 4, tx, meter=meter))
    check(tag + "Ended accepted", r and r["ok"], r)
    cdr = wait_cdr(e, sess)
    check(tag + "Ended -> CDR (energy 7.5e3 Wh - 1000 Wh = 6.5 kWh, EVSE kept)", cdr and cdr["total_energy"] == 6.5
          and cdr["cdr_location"]["evse_uid"] == evse and cdr["cdr_token"]["uid"] == "TAG1" and cdr["id"] == sess, cdr)
    got = wait_put(e, "/sessions/FR/AMA/" + sess, lambda b: b["status"] == "COMPLETED")
    check(tag + "Session COMPLETED", got and got["status"] == "COMPLETED", got)
    cid, ok, env = command(e, c, "STOP_SESSION", {"session_id": sess})
    check(tag + "STOP_SESSION of a completed session -> REJECTED", wait_result(e, cid) == "REJECTED", e.results.get(cid))

    # remote start with a token the eMSP never pushed
    tok = e.token_obj("APP-" + sid, True)
    tok["type"] = "APP_USER"
    cid, ok, env = command(e, c, "START_SESSION", {"token": tok, "location_id": loc, "evse_uid": evse,
                                                   "authorization_reference": "AUTH-" + sid})
    check(tag + "START_SESSION accepted", ok, env)
    p = s.pump_until("RequestStartTransaction")
    check(tag + "station gets RequestStartTransaction(idToken Central, evseId 1, remoteStartId)",
          p and p["idToken"] == {"idToken": "APP-" + sid, "type": "Central"} and p.get("evseId") == 1
          and isinstance(p.get("remoteStartId"), int), p)
    check(tag + "CommandResult ACCEPTED", wait_result(e, cid) == "ACCEPTED", e.results.get(cid))
    tx2 = "R%d" % (int(time.time()) % 100000)       # a short transaction id: "<station>-<tx>"
    sess2 = "%s-%s" % (sid, tx2)
    rid = p["remoteStartId"] if p else 0
    r = s.call("TransactionEvent", tx_event("Started", "RemoteStart", 0, tx2, evse=1, token=("APP-" + sid, "Central"),
                                            meter=wh(20000.0), remote=rid))
    check(tag + "remote-started transaction -> idTokenInfo Accepted (command's token)",
          r and r["ok"] and r["payload"].get("idTokenInfo", {}).get("status") == "Accepted", r)
    got = wait_put(e, "/sessions/FR/AMA/" + sess2, lambda b: b["status"] == "ACTIVE")
    check(tag + "Session auth_method COMMAND, authorization_reference, token of the command",
          got and got["auth_method"] == "COMMAND" and got.get("authorization_reference") == "AUTH-" + sid
          and got["cdr_token"]["type"] == "APP_USER" and got["cdr_token"]["party_id"] == "BRG", got)
    cid, ok, env = command(e, c, "UNLOCK_CONNECTOR", {"location_id": loc, "evse_uid": evse, "connector_id": "1"})
    p = s.pump_until("UnlockConnector")
    check(tag + "UNLOCK_CONNECTOR -> UnlockConnector(evseId 1, connectorId 1)", p == {"evseId": 1, "connectorId": 1}, p)
    check(tag + "CommandResult ACCEPTED (Unlocked)", wait_result(e, cid) == "ACCEPTED", e.results.get(cid))
    s.call("TransactionEvent", tx_event("Ended", "StopAuthorized", 1, tx2, meter=wh(23000.0)))
    cdr = wait_cdr(e, sess2)
    check(tag + "CDR of the remote session: COMMAND, authorization_reference, 3 kWh, id CDR-<session>",
          cdr and cdr["auth_method"] == "COMMAND" and cdr.get("authorization_reference") == "AUTH-" + sid
          and cdr["total_energy"] == 3.0 and cdr["id"] == "CDR-" + sess2, cdr)
    r = s.call("TransactionEvent", tx_event("Started", "Authorized", 0, str(uuid.uuid4()), evse=1, token=("NOPE", "ISO14443")))
    check(tag + "transaction with an unknown token -> idTokenInfo Invalid",
          r and r["ok"] and r["payload"].get("idTokenInfo", {}).get("status") == "Invalid", r)
    s.close()


async def result_of(e, cid, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end and cid not in e.results:
        await asyncio.sleep(0.05)
    return e.results.get(cid)


async def profiles_and_reservations(e, s, c, tx):
    """OCPI ChargingProfiles and reservations -> OCPP 1.6 calls."""
    sid = "CP1-%d" % tx
    purl = CPO + "/ocpi/%s/chargingprofiles/%s" % (V, sid)

    def cb():
        cid = uuid.uuid4().hex[:8]
        return cid, "%s/%s/cb/%s" % (e.base, V, cid)

    cid, u = cb()
    st, _, env = http("PUT", purl, c, V, {"response_url": u, "charging_profile": {
        "charging_rate_unit": "A", "min_charging_rate": 6.0,
        "charging_profile_period": [{"start_period": 0, "limit": 16.0}, {"start_period": 1800, "limit": 8.0}]}})
    check("[bridge] SetChargingProfile accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
    p = await s.wait_call("SetChargingProfile")
    cp = (p or {}).get("csChargingProfiles", {})
    sch = cp.get("chargingSchedule", {})
    check("[bridge] station gets SetChargingProfile (TxProfile of the transaction)", p and p.get("connectorId") == 1
          and cp.get("transactionId") == tx and cp.get("chargingProfilePurpose") == "TxProfile"
          and cp.get("chargingProfileKind") == "Relative" and sch.get("chargingRateUnit") == "A"
          and sch.get("minChargingRate") == 6.0
          and sch.get("chargingSchedulePeriod") == [{"startPeriod": 0, "limit": 16.0}, {"startPeriod": 1800, "limit": 8.0}], p)
    r = await result_of(e, cid)
    check("[bridge] ChargingProfileResult ACCEPTED from the station's answer", r == {"result": "ACCEPTED"}, r)

    s.replies["GetCompositeSchedule"] = {"status": "Accepted", "connectorId": 1, "scheduleStart": now(),
                                         "chargingSchedule": {"duration": 900, "chargingRateUnit": "A",
                                                              "chargingSchedulePeriod": [{"startPeriod": 0, "limit": 13.5}]}}
    cid, u = cb()
    st, _, env = http("GET", purl + "?duration=900&response_url=" + T.urllib.parse.quote(u, safe=""), c, V)
    check("[bridge] GET ActiveChargingProfile accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
    p = await s.wait_call("GetCompositeSchedule")
    check("[bridge] station gets GetCompositeSchedule", p == {"duration": 900, "connectorId": 1}, p)
    r = await result_of(e, cid) or {}
    prof = r.get("profile", {})
    check("[bridge] composite schedule -> ActiveChargingProfile", r.get("result") == "ACCEPTED" and prof.get("start_date_time")
          and prof.get("charging_profile", {}).get("charging_profile_period") == [{"start_period": 0, "limit": 13.5}]
          and prof["charging_profile"].get("duration") == 900, r)

    cid, u = cb()
    st, _, env = http("DELETE", purl + "?response_url=" + T.urllib.parse.quote(u, safe=""), c, V)
    check("[bridge] ClearProfile accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
    p = await s.wait_call("ClearChargingProfile")
    check("[bridge] station gets ClearChargingProfile of that profile", p == {"id": cp.get("chargingProfileId")}, p)
    s.replies["ClearChargingProfile"] = {"status": "Unknown"}
    r = await result_of(e, cid)
    check("[bridge] ClearProfileResult ACCEPTED", r == {"result": "ACCEPTED"}, r)
    cid, u = cb()
    http("DELETE", purl + "?response_url=" + T.urllib.parse.quote(u, safe=""), c, V)
    r = await result_of(e, cid)
    check("[bridge] station answers Unknown -> ClearProfileResult UNKNOWN", r == {"result": "UNKNOWN"}, r)

    # reservations
    curl = CPO + "/ocpi/%s/commands/" % V
    cid, u = cb()
    st, _, env = http("POST", curl + "RESERVE_NOW", c, V, {"response_url": u, "token": e.token_obj("TAG1", True),
                      "expiry_date": "2026-12-31T10:00:00Z", "reservation_id": "RES-1", "location_id": "LOC-CP1", "evse_uid": "CP1-1"})
    check("[bridge] RESERVE_NOW accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
    p = await s.wait_call("ReserveNow")
    check("[bridge] station gets ReserveNow", p and p.get("connectorId") == 1 and p.get("idTag") == "TAG1"
          and p.get("expiryDate") == "2026-12-31T10:00:00Z" and isinstance(p.get("reservationId"), int), p)
    check("[bridge] RESERVE_NOW result ACCEPTED", (await result_of(e, cid) or {}).get("result") == "ACCEPTED")
    cid, u = cb()
    st, _, env = http("POST", curl + "CANCEL_RESERVATION", c, V, {"response_url": u, "reservation_id": "RES-1"})
    check("[bridge] CANCEL_RESERVATION accepted", st == 200 and env["data"]["result"] == "ACCEPTED", (st, env))
    q = await s.wait_call("CancelReservation")
    check("[bridge] station gets CancelReservation with the same id", q and p and q == {"reservationId": p.get("reservationId")}, q)
    check("[bridge] CANCEL_RESERVATION result ACCEPTED", (await result_of(e, cid) or {}).get("result") == "ACCEPTED")
    cid, u = cb()
    http("POST", curl + "CANCEL_RESERVATION", c, V, {"response_url": u, "reservation_id": "RES-NOPE"})
    check("[bridge] unknown reservation -> UNKNOWN_RESERVATION", (await result_of(e, cid) or {}).get("result") == "UNKNOWN_RESERVATION")
    s.replies["ReserveNow"] = {"status": "Occupied"}
    cid, u = cb()
    http("POST", curl + "RESERVE_NOW", c, V, {"response_url": u, "token": e.token_obj("TAG1", True),
         "expiry_date": "2026-12-31T10:00:00Z", "reservation_id": "7", "location_id": "LOC-CP1", "evse_uid": "CP1-1"})
    p = await s.wait_call("ReserveNow", nth=2)
    check("[bridge] numeric reservation id kept", p and p.get("reservationId") == 7, p)
    check("[bridge] station Occupied -> EVSE_OCCUPIED", (await result_of(e, cid) or {}).get("result") == "EVSE_OCCUPIED")


def main():
    end = time.time() + 30
    while time.time() < end:
        try:
            st, _, _ = http("GET", CPO + "/ocpi/versions")
            if st == 401:
                break
        except Exception:
            pass
        time.sleep(0.2)
    e, c = asyncio.run(scenario())
    if STATION:
        scenario2(STATION, "2.0.1", "CS201", e, c)
        scenario2(STATION, "2.1", "CS21", e, c)
    check("[bridge] no bad Authorization from the CPO", not e.bad_auth, e.bad_auth)
    print("PASS: %d FAIL: %d" % (T.PASS, T.FAIL))
    sys.exit(0 if T.FAIL == 0 else 1)


main()
