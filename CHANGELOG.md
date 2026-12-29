# Changelog

## v0.2.0 — unreleased

- ChargingProfiles module (OCPI 2.2.1 and 2.3.0), CPO as receiver: GET
  ActiveChargingProfile, PUT SetChargingProfile, DELETE ClearProfile,
  answered with a ChargingProfileResponse by an application handler
  (`WithChargingProfileHandler`, `OcpiProfileRequest`), results POSTed to
  the eMSP's `response_url` (`CompleteChargingProfile`), ActiveChargingProfile
  updates PUT to the eMSP that set a profile (`PushActiveChargingProfile`).
  Listed in the version details when a handler is set; 404 in 2.1.1.
- Pushes retried with an exponential backoff (`WithPushRetry`), in order
  per party; given-up pushes listed (`FailedPushes`, `PendingPushes`)
  and counted (`PushRetries`, `PushesFailed`, `PushesExpired`). CDR
  pushes are written to the store until delivered, retried without a
  bound while the failure is temporary, parked after a permanent error
  until `RetryPush` / `ExpirePush`, and resumed after a restart
  (`LoadOutbox`).
- Commands: timeout per command (`OcpiCommand.TimeoutSec`, default
  `CommandTimeoutSec`): an accepted command the application never
  completes gets the result TIMEOUT; only the first completion is sent
  (`CompleteCommand` returns false otherwise).
- Bridge example: RESERVE_NOW / CANCEL_RESERVATION → OCPP ReserveNow /
  CancelReservation; SetChargingProfile / ClearProfile / GET
  ActiveChargingProfile → OCPP SetChargingProfile / ClearChargingProfile /
  GetCompositeSchedule (1.6 and 2.x payloads).
- PostgreSQL example: loads the outbox at start.
- `OcpiCpo.PushesFailed` now counts the pushes given up (it counted every
  failed attempt).
- `Ocpi.SleepMs` sleeps the whole delay (a sleep interrupted by a signal of
  the garbage collector returned early).
- Bridge example with OCPP 2.0.1 and 2.1 stations (tested with the
  amalgame-ev-ocpp `StationSim` through `tests/bridge_station.am`):
  - session ids `<station>-<tx>`, or a UUID kept in the store when that
    exceeds the 36 characters of an OCPI id (2.x UUID transaction ids made
    the Session invalid); STOP_SESSION and charging profiles find the
    station, EVSE and transaction through the bridge's transactions (or
    the stored Session), never by splitting the id; a TxProfile carries
    the string transaction id in 2.x;
  - TransactionEvent: the EVSE of the first event is kept, the Session is
    published once a token is known, the answer carries `idTokenInfo` from
    the eMSPs' tokens, an event without meter values keeps the energy;
  - energy: Energy.Active.Import.Register only (no phase, Wh / kWh, 2.x
    multiplier) minus the first reading; 1.6 subtracts `meterStart` (the
    absolute register was published) and StopTransaction keeps the
    transaction's connector (was 1);
  - START_SESSION: RequestStartTransaction with a `remoteStartId`; the
    transaction quoting it (1.6: the same idTag) gets the command's token,
    `auth_method` COMMAND and `authorization_reference`; UNLOCK_CONNECTOR
    passes the connector id.
  - stops on SIGTERM / SIGINT: the CSMS starts once the OCPI server
    answers, so that its signal handler is the one installed last (with
    net-http's, the CSMS never heard the signal and the process kept the
    OCPP port; with SO_REUSEPORT the next bridge on that port shared its
    stations with the old one).
- Load test (`tests/load/`, `docs/load.md`): fake eMSPs pulling the lists
  and pushing tokens while the CPO pushes EVSE status changes.
- `tests/run_tests.sh` builds with a private `TMPDIR` (amc's package
  objects in `$TMPDIR` are shared by concurrent builds), fails when a port
  it needs is already taken (listeners use SO_REUSEPORT, so a second
  server would share it silently) and waits for its servers to stop.

## v0.1.0

First version: OCPI 2.1.1, 2.2.1 and 2.3.0, CPO role.

- Versions and version details; credentials handshake (tokens A, B, C) in
  both directions, update and unregister; response envelope and status
  codes; X-Request-ID / X-Correlation-ID; routing headers on calls (2.2+).
- Locations, Sessions, CDRs, Tariffs sender: paginated lists (Link,
  X-Total-Count, X-Limit, date_from / date_to), single Location / EVSE /
  Connector, pushes to the eMSPs' receivers through an outbox thread.
- Tokens receiver (GET / PUT / PATCH), real-time authorization and token
  pulls against the eMSP; Commands receiver with asynchronous results.
- Typed objects and a validator generated from the data model extracted
  from the specification; projections onto 2.2.1 / 2.3.0 and 2.1.1
  conversions.
- Storage interface with an in-memory store; PostgreSQL store example;
  OCPP ↔ OCPI bridge example with amalgame-ev-ocpp.
