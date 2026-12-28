#!/usr/bin/env python3
"""examples/bridge: an OCPP 1.6 station and an OCPI 2.2.1 eMSP around the
bridge (standard library only).

  bridge_test.py <ocpi_port> <emsp_port> <ocpp_port>

The bridge runs with OCPI_TOKEN_A=BRIDGE-A.
"""
import asyncio
import base64
import json
import os
import struct
import sys
import threading
import time
import uuid

import emsp_test as T
from emsp_test import check, http

OCPI, EPORT, OCPP = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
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
        if got and got[-1][3]["kwh"] == 6.5:
            kwh = 6.5
            break
        time.sleep(0.05)
    check("[bridge] MeterValues -> Session kwh", kwh == 6.5)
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
    check("[bridge] StopTransaction -> CDR pushed", got and got[0][3]["id"] == "CDR-CP1-%d" % tx
          and got[0][3]["total_energy"] == 12.0, got and got[0][3])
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
    check("[bridge] no bad Authorization from the CPO", not e.bad_auth, e.bad_auth)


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
    asyncio.run(scenario())
    print("PASS: %d FAIL: %d" % (T.PASS, T.FAIL))
    sys.exit(0 if T.FAIL == 0 else 1)


main()
