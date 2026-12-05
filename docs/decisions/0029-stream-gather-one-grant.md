# Web ADR 0029 — On HTTP/2 and HTTP/3, a streamed response gathers one grant at a time, not 256 KiB

**Status:** proposed 2026-12-05. Amends Web ADR 0026 §2.2 for multiplexed streams; HTTP/1.1 keeps 256 KiB. Raised by
httpserver's handoff task 5: the memory gathering costs (up to 97 MiB at 128 h2c `/stream` connections, from 44).
**Scope:** `web_http`'s `Limits` (one field) and `Exchange`'s gather on a multiplexed stream. No change to HTTP/1.1, to
`flush`, `finish` or `send`, or to the serving loop's grant (Web ADR 0024 §6, `GRANT_FRAMES`).

## 1. Context

Web ADR 0026 gathers a streamed response's large writes up to `gatherBytes`, 256 KiB, chosen from HTTP/1.1, where it
took `/stream` from 1 220 to about 2 200 a second. On a multiplexed stream the gathered vector is the payload the stream
moves to the connection (§2.2), and the connection grants a stream at most `GRANT_FRAMES` (4) frames at a time,
64 KiB at the default frame size (Web ADR 0024 §6).

**Measured** on the Xeon D-2123IT (`rq`): httpserver's bench with CeeSafe.Web `38e7c02` and ceesafec 0.95.51, one
worker on CPU 0, h2load on CPUs 2 and 3, `-m 1`, 8 s after a 1 s warm-up; `gatherBytes` set through the bench for the
measurement, two runs each. Responses a second, and the worker's peak resident size:

| h2c `/stream` (1 MiB in 16 KiB writes) | 128 connections | peak | 16 connections | peak |
|---|---:|---:|---:|---:|
| `gatherBytes` 0 (each write at once) | 1 007, 1 024 | 26 MiB | | |
| 32 KiB | 1 184, 1 150 | 35 MiB | 1 303, 1 306 | 8.1 MiB |
| **64 KiB (one grant)** | **1 245, 1 264** | **47 to 52 MiB** | **1 386, 1 401** | **10.2 MiB** |
| 96 KiB | 1 022, 1 056 | 49 MiB | 1 220, 1 233 | 10.2 MiB |
| 128 KiB | 1 071, 1 053 | 57 to 59 MiB | 1 200 | 11.4 MiB |
| 256 KiB (today) | 1 043, 1 044, 1 072, 1 056 | 72 to 78 MiB | 1 193 | 13.7 MiB |

Hyper on the same CPUs, 128 connections: 1 383, 1 385. One grant is a sharp optimum: 96 KiB is worse than 32. A
payload that is one grant goes out in the turn that grants it; a larger one waits for a second grant with part of it
sent, and the stream holds its next vector meanwhile.

HTTP/1.1 is the other way round (16 connections): 256 KiB 2 106 to 2 133, 128 KiB 2 154 to 2 161, 64 KiB 1 907 to
1 912, 0 about 1 230. So one size does not serve both.

## 2. Decision

### 2.1 `Limits.streamGatherBytes`

`Limits` gains `streamGatherBytes: usize`, **65 536** by default: what a multiplexed stream (HTTP/2, HTTP/3) gathers
before it hands the vector to the connection. `gatherBytes` stays 256 KiB and applies to HTTP/1.1 only. Everything else
of Web ADR 0026 holds: the vector is sent when full, on `flush`, or at the end; 0, or no more than the write buffer,
sends each large write at once.

64 KiB is four frames of the default `SETTINGS_MAX_FRAME_SIZE`, the serving loop's grant. A server that raises its
frame size, or `GRANT_FRAMES`, raises this with it; the exchange does not know the frame size, so it is a limit, not
a computed value.

### 2.2 What does not change

The HTTP/2 serving loop and its grant, HTTP/1.1's gather, `send` and `sendOwned` (not gathered, Web ADR 0026 §6), an
isolated request's relayed exchange, and the proxy's flush on a short read.

## 3. Options weighed

- **A. `gatherBytes` 64 KiB for everything:** HTTP/1.1 `/stream` loses 10 %.
- **B. Gather to one grant computed from the connection's frame size:** exact, but the exchange would need the
  connection's settings, which `web_http` does not see; a later ADR if servers raise the frame size.
- **C. Keep 256 KiB:** 15 to 20 % slower on h2c `/stream` and about 25 MiB more at 128 connections.

## 4. Consequences and tests

- h2c `/stream` 1 245 to 1 264 a second at 128 connections from about 1 050 (Hyper 1 384), peak memory about
  50 MiB from about 75; 16 connections 1 386 to 1 401 from 1 193.
- Tests (`web_http2`, `web_http3`): a 1 MiB body of 16 KiB writes reaches the connection as 16 payloads of 64 KiB
  (counted at the stream port), whole and in order; `streamGatherBytes` 0 sends each write at once; HTTP/1.1 still
  gathers 256 KiB (4 sends for 1 MiB).
- Measured again: h2c and HTTP/3 `/stream` at 16 and 128 connections on one CPU and on four workers; HTTP/1.1
  unchanged.

## 5. Questions for the owner

1. A field of its own for multiplexed streams, 64 KiB by default (§2.1), rather than one size (§3 A)? Recommended:
   yes.
2. HTTP/3 with the same default, measured in the implementation rather than before? Recommended: yes; its streams'
   payloads also cross to the connection whole (Web ADR 0024 §2.4).
