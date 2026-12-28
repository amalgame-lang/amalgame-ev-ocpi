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
  also an OCPI CPO: station status → EVSE status, transactions → Sessions
  and CDRs, `Authorize` against the tokens pushed by eMSPs, OCPI
  START_SESSION / STOP_SESSION / UNLOCK_CONNECTOR → OCPP calls whose answers
  become the command results; RESERVE_NOW / CANCEL_RESERVATION →
  ReserveNow / CancelReservation; OCPI SetChargingProfile / ClearProfile /
  GET ActiveChargingProfile → OCPP SetChargingProfile (a TxProfile of the
  session's transaction) / ClearChargingProfile / GetCompositeSchedule
  (OCPP 1.6 and 2.x payloads; the test drives 1.6). The CSMS fibers and
  the OCPI threads meet through the store and queues drained on a fiber.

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
- `bridge_test.py` — an OCPP 1.6 station and a 2.2.1 eMSP around the
  bridge, charging profiles and reservations included (39 checks).

Result on WSL2 Debian, amc 0.9.5 and 0.9.6: 453 passed, 0 failed
(PostgreSQL test included).

## Generated code

`tools/fetch_spec.sh` (specification text, git-ignored) →
`tools/extract_model.py` (`model/*.json`, committed) → `tools/gen.py`
(`gen/model.am`, `runtime/Amalgame_Ev_Ocpi_Model.h`, the class list in
`amalgame.toml`). See `SPEC.md` for the source and licence.

## Notes for amc 0.9.5 and 0.9.6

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
