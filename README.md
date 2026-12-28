# amalgame-ev-ocpi

OCPI (Open Charge Point Interface) 2.1.1, 2.2.1 and 2.3.0 for
[Amalgame](https://github.com/amalgame-lang/Amalgame), for the charge
point operator (CPO) role: the roaming interface through which a CPO
publishes its charging locations, sessions, CDRs and tariffs to eMobility
service providers (eMSPs) or a hub, receives their tokens, and executes
their remote commands.

Built on Mosaic (`amalgame-web`) for the server and on the net-http client
(HTTPS) for the calls to the other parties.

## Installation

```
amc package add github.com/amalgame-lang/amalgame-ev-ocpi@v0.1.0
```

```amalgame
import Amalgame.Ev.Ocpi

let cpo = OcpiCpo.New("FR", "AMA", "My CPO", "https://cpo.example.com/ocpi")
    .WithStore(OcpiStore.Memory())
    .WithCommandHandler((c: OcpiCommand) => {
        // START_SESSION, STOP_SESSION, RESERVE_NOW, CANCEL_RESERVATION,
        // UNLOCK_CONNECTOR: queue it for the chargers, answer now,
        // then later cpo.CompleteCommand(c, "ACCEPTED", "")
        return "ACCEPTED"
    })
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
| Validation of received objects (types, lengths, required fields, enums) → 400 / 2001 | yes | yes | yes (open enums) |

Status codes used: 1000; 2000 (401 bad token, 405), 2001 (400 invalid
payload or parameter), 2003 (404 unknown location / EVSE / connector, or a
command on an unknown location), 2004 (404 unknown token; 2000 in 2.1.1),
3001 / 3002 / 3003 during registration (the party's API cannot be used,
no common version, no endpoints), 3002 (404 unknown version in the path).

**Not covered:** ChargingProfiles, HubClientInfo, the eMSP role (as a
server), Sessions `charging_preferences` (PUT), GET of a single Session /
CDR / Tariff (not part of the sender interface), command timeouts (a
command the application never completes stays pending), retries of
failed pushes (counted in `PushesFailed` / `LastPushError`, logged), the
2.3.0 additions Parking, EVSE `accepted_service_providers` and payment /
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
  without blocking other requests. Pushes and command results go through
  an outbox drained by one thread, in order. The store, the party list and
  the outbox share one lock. The net-http client blocks its thread: do not
  call `Authorize`, `Register` or `PullTokens` from a fiber that serves
  other connections.

## Examples

- `examples/pg-store/pg_cpo.am` — CPO with a PostgreSQL store (database
  `ocpi` in the tests).
- `examples/bridge/bridge.am` — an OCPP CSMS (amalgame-ev-ocpp) that is
  also an OCPI CPO: station status → EVSE status, transactions → Sessions
  and CDRs, `Authorize` against the tokens pushed by eMSPs, OCPI
  START_SESSION / STOP_SESSION / UNLOCK_CONNECTOR → OCPP calls whose answers
  become the command results. The CSMS fibers and the OCPI threads meet
  through the store and a command queue drained on a fiber.

## Tests

`tests/run_tests.sh [amc]` (Linux, python3, ports 18300–18320) exits
non-zero on any failure:

- `unit_test.am` — helpers, validation, projections, 2.1.1 conversions,
  store, typed objects (62 checks);
- `emsp_test.py` against `cpo_server.am` — three fake eMSPs (2.1.1, 2.2.1,
  2.3.0) run the whole credentials handshake, pull every list across pages
  and check the shape per version, push tokens, send all commands and
  receive their asynchronous results, receive the CPO's pushes, answer
  real-time authorization and token pulls, update and delete their
  credentials; a fourth eMSP is registered, updated and unregistered from
  the CPO side; error cases 401, 404 / 2003 / 2004, 400 / 2001, 405
  (259 checks);
- `pg_test.py` — the PostgreSQL store across a restart (9 checks, when
  `psql` reaches a database);
- `bridge_test.py` — an OCPP 1.6 station and a 2.2.1 eMSP around the
  bridge (20 checks).

Result on WSL2 Debian, amc 0.9.5: 343 passed, 0 failed (PostgreSQL test
run separately, outside the network namespace: 9 passed).

## Generated code

`tools/fetch_spec.sh` (specification text, git-ignored) →
`tools/extract_model.py` (`model/*.json`, committed) → `tools/gen.py`
(`gen/model.am`, `runtime/Amalgame_Ev_Ocpi_Model.h`, the class list in
`amalgame.toml`). See `SPEC.md` for the source and licence.

## Notes for amc 0.9.5

- A lambda cannot call a static method of its own enclosing class (C
  compile error); call it through an instance method or another class.

## Licence

Apache-2.0, see `LICENSE` and `NOTICE.md`. OCPI is © EVRoaming Foundation,
CC BY-ND 4.0 (see `SPEC.md`).
