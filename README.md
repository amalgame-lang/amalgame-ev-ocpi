# amalgame-ev-ocpi

OCPI (Open Charge Point Interface) 2.1.1, 2.2.1 and 2.3.0 for
[Amalgame](https://github.com/amalgame-lang/Amalgame), for the charge
point operator (CPO) role: the roaming interface through which a CPO
publishes its charging locations, sessions, CDRs and tariffs to eMobility
service providers (eMSPs) or a hub, receives their tokens, executes their
remote commands and applies their charging profiles.

Built on Mosaic (`amalgame-web`) for the server and on the net-http client
(HTTPS) for the calls to the other parties.

## Installation

```
amc package add github.com/amalgame-lang/amalgame-ev-ocpi@v0.2.0
```

```amalgame
import Amalgame.Ev.Ocpi

let cpo = OcpiCpo.New("FR", "AMA", "My CPO", "https://cpo.example.com/ocpi")
    .WithStore(OcpiStore.Memory())
    .WithCommandHandler((c: OcpiCommand) => {
        // START_SESSION, STOP_SESSION, RESERVE_NOW, CANCEL_RESERVATION,
        // UNLOCK_CONNECTOR: queue it for the chargers, answer now,
        // then later cpo.CompleteCommand(c, "ACCEPTED", ""); a command
        // not completed within c.TimeoutSec (30 s) gets TIMEOUT
        return "ACCEPTED"
    })
    .WithChargingProfileHandler((r: OcpiProfileRequest) => {
        // ActiveChargingProfile (GET), SetChargingProfile (PUT) or
        // ClearProfile (DELETE) on session r.SessionId: answer now, then
        // later cpo.CompleteChargingProfile(r, "ACCEPTED", profile or null)
        return "ACCEPTED"
    })
    .WithPushRetry(8, 1000, 600000)      // attempts, first delay, maximum delay (ms)
cpo.AllowTokenA("token-given-to-the-emsp", "Some eMSP")
cpo.PutLocation(location.Raw)            // an OcpiLocation built with the typed classes
cpo.Serve(8080)                          // blocks
```

## Coverage

| | 2.1.1 | 2.2.1 | 2.3.0 |
|---|---|---|---|
| Versions, version details | yes | yes (endpoint roles) | yes |
| Credentials: registration by the eMSP (token A → B → C), update (PUT), unregister (DELETE), GET | yes (flat credentials) | yes (roles) | yes |
| Credentials: registration started by the CPO (`Register`, `UpdateCredentials`, `Unregister`), newest common version | yes | yes | yes |
| Authorization header | `Token x` | `Token base64(x)` (clear accepted on receipt) | same |
| Response envelope (`data`, `status_code`, `status_message`, `timestamp`) | yes | yes | yes |
| X-Request-ID / X-Correlation-ID (echoed; sent on calls) | X-Request-ID | yes | yes |
| OCPI-from / OCPI-to routing headers on calls | — | yes | yes |
| Locations sender: list, one Location / EVSE / Connector; push PUT and EVSE status PATCH | yes (converted) | yes | yes |
| Sessions sender: list; push PUT to the token's eMSP | yes (converted) | yes | yes |
| CDRs sender: list; push POST to the token's eMSP | yes (converted) | yes | yes |
| Tariffs sender: list; push PUT | yes (converted) | yes | yes (prices converted) |
| Pagination: offset, limit, date_from, date_to, Link, X-Total-Count, X-Limit | yes | yes | yes |
| Tokens receiver: GET, PUT, PATCH | yes | yes (`?type=`) | yes |
| Tokens: real-time authorization (POST …/authorize), pull of the eMSP's token list (follows Link) | yes | yes | yes |
| Commands receiver with asynchronous results to `response_url` | yes (CommandResponse) | yes (CommandResult) | yes |
| Commands: timeout (result TIMEOUT when the charge point never answers; a later completion is not sent) | yes | yes | yes |
| ChargingProfiles receiver: GET ActiveChargingProfile, PUT SetChargingProfile, DELETE ClearProfile, asynchronous results to `response_url` | — (not in 2.1.1: 404) | yes | yes |
| ChargingProfiles sender side: PUT of ActiveChargingProfile updates to the eMSP that set a profile | — | yes | yes |
| Pushes (Locations, EVSE status, Sessions, CDRs, Tariffs, command and profile results) retried with an exponential backoff, in order per party | yes | yes | yes |
| CDR pushes kept in the store until delivered or expired (`LoadOutbox` after a restart), failed pushes listed | yes | yes | yes |
| Validation of received objects (types, lengths, required fields, enums) → 400 / 2001 | yes | yes | yes (open enums) |

Status codes used: 1000; 2000 (401 bad token, 405, 404 ChargingProfiles
in 2.1.1), 2001 (400 invalid payload or parameter: a SetChargingProfile
that does not match the model, a missing `duration` or `response_url`),
2003 (404 unknown location / EVSE / connector, or a command on an unknown
location), 2004 (404 unknown token; 2000 in 2.1.1),
3001 / 3002 / 3003 during registration (the party's API cannot be used,
no common version, no endpoints), 3002 (404 unknown version in the path).

A ChargingProfiles request on an unknown session is answered
`UNKNOWN_SESSION`, on a session of another eMSP `REJECTED` (a party with
the HUB role may act on every session), and `NOT_SUPPORTED` without a
handler (the module is then not listed in the version details).

**Not covered:** HubClientInfo, the eMSP role (as a server), Sessions
`charging_preferences` (PUT), GET of a single Session / CDR / Tariff (not
part of the sender interface), `TOO_OFTEN` (left to the handler), a
timeout result for ChargingProfiles requests (ChargingProfileResultType
has no such value: the request is dropped after its timeout, counted in
`ProfilesTimedOut`), a bound on the outbox size during a long outage of
an eMSP, the 2.3.0 additions Parking, EVSE `accepted_service_providers` and payment /
invoice reconciliation beyond carrying the fields, per-party filtering of
the lists (a hub sees everything), hub routing of requests from several
parties through one connection (the headers are sent and echoed only).

## How it works

- **Stored shape.** Objects are stored as JSON in the 2.2.1 shape with the
  optional fields 2.3.0 adds (`help_phone`, connector `capabilities`, EVSE
  `parking`…). They are validated against the 2.2.1 model when published.
  Per request they are projected onto 2.2.1 (2.3.0 fields dropped), onto
  2.3.0 (`Price` excl_vat / incl_vat → `before_taxes` / `taxes`, Tariff
  `min_price` / `max_price` → `PriceLimit`, `tax_included` = NO when
  absent) or converted to 2.1.1 (`Ocpi211`: connector voltage / amperage /
  tariff_id, location `type`, sessions and CDRs with `auth_id`, an embedded
  location, numeric costs, flat credentials, 2.1.1 tokens and commands).
- **Typed objects.** `gen/model.am` has one class per OCPI object
  (`OcpiLocation`, `OcpiEVSE`, `OcpiSession`, `OcpiCDR`, `OcpiToken`…):
  getters and setters over the JSON object (`Raw`), `Of`, `Parse`,
  `ToJson`.
- **Validation.** `OcpiValidator.Check(version, object, json, partial)`
  checks types, maximum lengths, required fields (not for a PATCH), list
  cardinality, date-times and enum values against the model of the version.
  Unknown fields are accepted.
- **Storage.** `OcpiStore` is four closures (put, get, delete, list with
  date range and paging). `OcpiStore.Memory()` is in memory;
  `examples/pg-store` keeps everything (parties included) in one
  PostgreSQL table, so registrations survive a restart
  (`cpo.LoadParties()` at start).
- **Threads.** The server runs one thread per connection
  (`WebApp.ServeMt`): a handler can call the other party (registration)
  without blocking other requests. Pushes and command / profile results go
  through an outbox drained by one thread, in order per party; another
  thread expires commands and profile requests past their timeout. The
  store, the party list and the outbox share one lock. The net-http
  client blocks its thread: do not call `Authorize`, `Register` or
  `PullTokens` from a fiber that serves other connections.
- **Retries.** A failed push is retried when the failure looks temporary
  (no answer, HTTP 5xx / 408 / 429, OCPI 3xxx / 4xxx), after
  `PushBaseDelayMs` doubled at every attempt up to `PushMaxDelayMs`, at
  most `PushMaxAttempts` times (`WithPushRetry`; defaults 8, 1 s, 10 min).
  While a push to a party waits for its retry, the following pushes to
  that party wait too (an EVSE status never overtakes an older one).
  Then the push is given up: `PushesFailed`, `LastPushError`, logged,
  listed by `FailedPushes()` (the last `MaxFailedKept`). CDR pushes are
  written to the store (kind `outbox`) when queued and removed when
  delivered: they are retried without a bound while the failure is
  temporary, and parked in `FailedPushes()` after a permanent one (an
  OCPI 2xxx error, the party unregistered) until `RetryPush(id)`,
  `RetryFailedPushes()` or `ExpirePush(id)`; `LoadOutbox()` at start
  resumes them after a restart. Counters: `PushesSent`, `PushRetries`,
  `PushesFailed`, `PushesExpired`, `CommandsTimedOut`,
  `ProfilesTimedOut`; `PendingPushes()` lists what waits, with the
  number of attempts and the last error.

## Examples

- `examples/pg-store/pg_cpo.am` — CPO with a PostgreSQL store (database
  `ocpi` in the tests); undelivered CDR pushes survive a restart.
- `examples/bridge/bridge.am` — an OCPP CSMS (amalgame-ev-ocpp) that is
  also an OCPI CPO, for 1.6, 2.0.1 and 2.1 stations: station status → EVSE
  status, transactions → Sessions and CDRs, `Authorize` against the tokens
  pushed by eMSPs, OCPI START_SESSION / STOP_SESSION / UNLOCK_CONNECTOR →
  OCPP calls whose answers become the command results; RESERVE_NOW /
  CANCEL_RESERVATION → ReserveNow / CancelReservation; OCPI
  SetChargingProfile / ClearProfile / GET ActiveChargingProfile → OCPP
  SetChargingProfile (a TxProfile of the session's transaction) /
  ClearChargingProfile / GetCompositeSchedule. The CSMS fibers and the
  OCPI threads meet through the store and queues drained on a fiber.

  | OCPP | 1.6 | 2.0.1 / 2.1 |
  |---|---|---|
  | EVSE status | StatusNotification `connectorId` → EVSE `<station>-<n>` | StatusNotification `evseId` (Occupied → CHARGING) |
  | Session start | StartTransaction (`meterStart`) | TransactionEvent Started; published once a token is known (cable plugged in first, token later) |
  | Energy | MeterValues: Energy.Active.Import.Register − meterStart | TransactionEvent `meterValue`: same measurand (no phase), Wh / kWh, `unitOfMeasure.multiplier`, minus the first reading; kept when an event has none |
  | Session end | StopTransaction → COMPLETED + CDR | TransactionEvent Ended → COMPLETED + CDR; the EVSE of the first event is kept |
  | Token check | Authorize | Authorize, and `idTokenInfo` in the TransactionEvent answer (Accepted / Blocked / Invalid) |
  | START_SESSION | RemoteStartTransaction; the StartTransaction with that idTag gets the command's token | RequestStartTransaction with `remoteStartId` (RFID → ISO14443, other types → Central); the TransactionEvent quoting it gets the command's token |
  | STOP_SESSION | RemoteStopTransaction | RequestStopTransaction (string transaction id) |
  | UNLOCK_CONNECTOR | UnlockConnector | UnlockConnector (`evseId`, `connectorId`) |
  | RESERVE_NOW / CANCEL_RESERVATION | ReserveNow (`reservationId` an integer) / CancelReservation | ReserveNow (`id`, `idToken` Central, `evseId`) / CancelReservation |
  | Charging profiles on a session | SetChargingProfile `csChargingProfiles` TxProfile (`transactionId` a number), ClearChargingProfile, GetCompositeSchedule (`connectorId`) | SetChargingProfile `chargingProfile` TxProfile (`transactionId` the string id), ClearChargingProfile, GetCompositeSchedule (`evseId`) |

  Sessions started by START_SESSION have `auth_method` COMMAND and the
  command's `authorization_reference`. Session ids are
  `<station>-<transaction id>`, or a UUID when that would exceed the 36
  characters of an OCPI id (2.x UUID transaction ids); the mapping is kept
  in the store (the example uses the in-memory store), and commands and
  charging profiles find the station, EVSE and transaction through it,
  never by splitting the id. Not mapped: several connectors per EVSE (one
  connector "1" is published, the last connector status wins),
  `chargingState` (SuspendedEV… stay CHARGING), `offline: true` events
  (handled like the others), cost (a fixed example price), real-time
  authorization (tokens must be pushed or pulled beforehand), state across
  a restart of the bridge beyond what the store keeps (running
  transactions, pending remote starts, profile and reservation ids).
- Running a CSMS in production (build, systemd, TLS and security profiles,
  reverse proxy, PostgreSQL, sizing, OCPI onboarding, upgrades): see the
  [deployment guide](https://github.com/amalgame-lang/amalgame-ev-ocpp/blob/main/docs/deployment.md)
  of amalgame-ev-ocpp.

## Tests

`tests/run_tests.sh [amc]` (Linux, python3, ports 18300–18320) exits
non-zero on any failure:

- `unit_test.am` — helpers, validation, projections, 2.1.1 conversions,
  store, typed objects, outbox records and retry policy (72 checks);
- `emsp_test.py` against `cpo_server.am` — three fake eMSPs (2.1.1, 2.2.1,
  2.3.0) run the whole credentials handshake, pull every list across pages
  and check the shape per version, push tokens, send all commands and
  receive their asynchronous results, receive the CPO's pushes, answer
  real-time authorization and token pulls, update and delete their
  credentials; command timeouts (TIMEOUT, late completion not sent);
  ChargingProfiles per version (GET / PUT / DELETE, results, errors,
  ActiveChargingProfile update, timeout); a fourth eMSP is registered,
  updated and unregistered from the CPO side; a fifth eMSP goes down and
  up again (pushes delivered in order, status push given up, CDR kept and
  retried beyond the limit, CDR parked after a permanent error, retried
  on demand, expired); error cases 401, 404 / 2003 / 2004, 400 / 2001, 405
  (327 checks);
- `pg_test.py` — the PostgreSQL store across restarts, including a CDR
  push queued while the eMSP is down and delivered after a restart (13
  checks, when `psql` reaches a database);
- `bridge_test.py` — a 2.2.1 eMSP around the bridge with an OCPP 1.6
  station (written in the test) and 2.0.1 and 2.1 stations (amalgame-ev-ocpp
  `StationSim`, driven line by line through `tests/bridge_station.am`):
  status, Authorize, local and remote-started sessions with UUID and short
  transaction ids, energy, CDRs, the commands, reservations, charging
  profiles (117 checks).

Result on WSL2 Debian, amc 0.9.5 and 0.9.6: 529 passed, 0 failed
(PostgreSQL test included).

`tests/run_tests.sh` gives its builds a private `TMPDIR`: amc writes
package objects to `$TMPDIR/amc-pkg-<amc version>-<name>.o`, and two
concurrent builds of different revisions of this package with the same
amc can otherwise link each other's objects (seen as crashes).
It also fails when one of its ports is already taken: the servers listen
with SO_REUSEPORT, so a second server on a busy port (a concurrent run on
the same `OCPI_TEST_PORT`, a server left over by an earlier run) binds
without an error and shares the connections with the first one.

### Load

`tests/load/run_load.sh [amc] <locations> <emsps> <seconds> <status_rate>`:
N fake eMSPs register, pull the paginated Locations / Sessions / CDRs and
push Tokens while the CPO pushes EVSE status changes. Summary (WSL 2, a
shared 12-thread laptop, amc 0.9.6, measured on v0.1.0; details and
analysis in [docs/load.md](docs/load.md)):

| Locations | eMSPs | Requests/s | p50 / p99 | CPO RSS | Errors |
|---|---|---|---|---|---|
| 1 000 | 1 | 78 | 12 / 43 ms | 70 MB | 0 |
| 1 000 | 10 | 36 | 247 / 668 ms | 240 MB | 0 |
| 1 000 | 50 | 27 | 1.7 / 5.0 s | 950 MB | 0 |
| 10 000 | 10 | 33 | 297 / 662 ms | 337 MB | 0 |
| 10 000 | 50 | 26 | 2.0 / 5.3 s | 850 MB | 0 |

List requests are bound by the garbage collector: the standard JSON
parser allocates about 280 bytes per byte parsed and every page parses
its 100 stored objects, so more concurrent eMSPs bring less throughput.
A 15-minute run (10 000 Locations, 10 eMSPs at a gentler pace, 107
status pushes/s) had no error, no failed push and a flat RSS (231.5 to
233.9 MB).

## Generated code

`tools/fetch_spec.sh` (specification text, git-ignored) →
`tools/extract_model.py` (`model/*.json`, committed) → `tools/gen.py`
(`gen/model.am`, `runtime/Amalgame_Ev_Ocpi_Model.h`, the class list in
`amalgame.toml`). See `SPEC.md` for the source and licence.

## Notes for amc 0.9.5 and 0.9.6

- A class whose fields are used before its declaration in the same file
  does not compile with amc 0.9.5 (incomplete C type): declare it first.
- A lambda cannot call a static method of its own enclosing class (C
  compile error); call it through an instance method or another class.
- A variable captured only by a lambda nested in another lambda is not
  passed through the outer one (C compile error, "undeclared"): name it
  in the outer lambda (`let me = cpo`).
- A field read on a generic list element (`list.Get(i).Field`) does not
  compile; assign the element to a typed local first.

## Licence

Apache-2.0, see `LICENSE` and `NOTICE.md`. OCPI is © EVRoaming Foundation,
CC BY-ND 4.0 (see `SPEC.md`).
