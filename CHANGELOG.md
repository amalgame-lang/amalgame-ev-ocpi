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
