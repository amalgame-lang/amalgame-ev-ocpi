# Load test (v0.1.0)

`tests/load/` measures the CPO under several fake eMSPs at once:

- `cpo_load.am` — a CPO (in-memory store, page size `X-Limit` 100) seeded
  with N Locations (2 EVSEs, 3 connectors each, about 1.2 KB of JSON),
  N Sessions and N CDRs, a token A per eMSP, and a thread that makes EVSE
  status changes at a given rate (each one is PATCHed to every registered
  eMSP through the outbox);
- `loadgen.py` (Python standard library) — registers the eMSPs (OCPI
  2.2.1 credentials handshake), then:
  1. **sync**: every eMSP pulls the whole Locations list at once, following
     the `Link` headers;
  2. **steady**, for a given time: every eMSP loops over GET a page of
     Locations at a random offset, a page of Sessions, a page of CDRs, PUT
     a Token (1 000 uids per eMSP, so the store does not grow), over one
     keep-alive connection, with no pause (closed loop) unless `--think`;
  3. one HTTP server in the generator plays the eMSPs' receivers and
     counts the pushes;
- `run_load.sh [amc] <locations> <emsps> <seconds> <status_rate> [loadgen options]`
  builds and runs both (ports `OCPI_LOAD_PORT`, default 18390, and the
  next one).

It samples the CPO's RSS and CPU time from `/proc` and prints a summary and
one `RESULT` JSON line.

## Results

WSL 2 Debian (kernel 6.18), Intel i7-1255U laptop (2 performance + 8
efficiency cores, 12 threads), amc 0.9.6, 28 December 2026. **The machine
was shared with other jobs**: the load average was 1.8 to 9.7 at the start
of the runs (see the table) and the generator itself (6 Python processes)
runs on the same machine. Treat the numbers as orders of magnitude.

Steady phase, 60 s, closed loop, status changes requested at 10/s:

| Locations (and Sessions, CDRs) | eMSPs | Requests/s | p50 / p99, all requests | Locations page (100) p50 / p99 | Sessions page p50 | Token PUT p50 / p99 | CPO CPU | CPO RSS | Errors | Load avg. at start |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 000 | 1 | 78 | 12 / 43 ms | 21 / 52 ms | 9 ms | 0.9 / 1.9 ms | 113 % | 70 MB | 0 | 4.5 |
| 1 000 | 10 | 36 | 247 / 668 ms | 547 / 751 ms | 198 ms | 3 / 23 ms | 475 % | 235–242 MB | 0 | 1.8 |
| 1 000 | 50 | 27 | 1.7 / 5.0 s | 3.5 / 5.1 s | 1.3 s | 15 / 138 ms | 671 % | 710–964 MB | 0 | 3.2 |
| 10 000 | 10 | 33 | 297 / 662 ms | 577 / 705 ms | 224 ms | 3 / 39 ms | 475 % | 266 → 337 MB | 0 | 20.8 |
| 10 000 | 50 | 26 | 2.0 / 5.3 s | 3.6 / 5.7 s | 1.3 s | 31 / 191 ms | 696 % | 287 → 850 MB | 0 | 9.7 |

Full Locations sync, all eMSPs at once:

| Locations | eMSPs | Pages in all | Time per eMSP | Page p50 |
|---|---|---|---|---|
| 1 000 | 1 | 10 | 0.2 s | 18 ms |
| 1 000 | 10 | 100 | 4.5 s | 427 ms |
| 1 000 | 50 | 500 | 35 s | 3.6 s |
| 10 000 | 10 | 1 000 | 55 s | 544 ms |

EVSE status pushes (PATCH to every eMSP, one outbox thread, a new
connection per push): 31 (one eMSP) to 157 PATCH/s were delivered during the steady
phases, every one of them (`pushes_failed` 0). With 50 eMSPs the outbox
fell behind (2 700 and 200 waiting at the end, drained in 3.5 s and 5 s)
and the status thread itself was held back (6.4 and 5.2 changes/s instead
of 10). In these runs the thread paced itself with `Ocpi.SleepMs`, which
ends early when the collector signals the thread (`nanosleep` is not
resumed after `EINTR` in v0.1.0; v0.2.0 resumes it), so with one eMSP it
made 31 changes/s instead of 10; `cpo_load` now paces on the monotonic
clock.

Endurance, 15 minutes: 10 000 Locations, 10 eMSPs with a 500 ms pause
between requests, status changes at 10/s (load average 15.4 at the start
from other jobs, 1.0 at the end):

| Requests | Requests/s | p50 / p99 / max | Errors | PATCH pushes delivered | Push failures | CPO CPU | CPO RSS (every 10 s) |
|---|---|---|---|---|---|---|---|
| 17 114 | 19 | 15 / 125 / 1 035 ms | 0 | 96 390 (107/s), outbox empty at the end | 0 | 43 % | 233.9 MB at 10 s, 231.5 MB at 890 s, between 231.5 and 233.9 MB throughout |

No memory growth over the run.

## What limits it

Throughput goes **down** when eMSPs are added (78 requests/s with one,
about 30 with 10 or 50) while the CPU use goes up to 5–7 cores. Sampling
the threads of the CPO during a run with 10 eMSPs: almost all of its CPU
time (98 %) is in the garbage collector's 11 marker threads, the request threads
being stopped most of the time. With `GC_PRINT_STATS`, 10 eMSPs cause about
10 full collections per second, each freeing about 90 MB: the CPO
allocates about 20 MB per request.

The source is the JSON parser of the standard library
(`Amalgame.Formats.Json`, `Json.Parse`), which allocates about 280 bytes
per byte of input (79 KB for a 284-byte Location, measured with
`GC_get_total_bytes`). A list request parses every stored object of the
page (100 × 1.2 KB), projects it onto the requested version and encodes
the page: single-threaded, per Location, parse 122 µs, projection 25 µs,
encoding 14 µs; the in-memory store's scan for a page is negligible
(0.16 ms at offset 1 000 of 2 000), which is why 10 000 Locations behave
like 1 000. Larger heaps (`GC_FREE_SPACE_DIVISOR=1`,
`GC_INITIAL_HEAP_SIZE=2G`) or a single marker thread (`GC_MARKERS=1`) did
not help (26 to 27 requests/s against 41 without them, 10 eMSPs, 25 s runs).

Ways to raise it, none of them in v0.1.0: keep each object's encoded
projection per version (2.1.1, 2.2.1, 2.3.0) next to the stored JSON and
build list pages from those strings without parsing; or a parser that
allocates less. Token PUTs (one small object) stay fast under load.

For sizing: eMSPs usually pull the full lists rarely (at start-up, or
nightly) and rely on pushes otherwise. One eMSP alone got 1 000
Locations in 0.2 s (10 pages of about 20 ms; about 2 s for 10 000 by
extrapolation); 10 eMSPs syncing at
once take about 55 s each. Stagger full syncs, and expect a few tens of
list requests per second in all for one CPO process.
