# Changelog

## v0.1.0 — unreleased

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
