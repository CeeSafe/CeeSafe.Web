# Web ADR 0031 — An HTTP/2 stream's task costs less to start and to end

**Status:** accepted 2026-12-06 (the owner: "I accept the Web ADR 0031 as written and go ahead with your
recommendations."): §6's three questions as recommended, §3.1 now, a CeeSafe ADR for §3.2, no inline mode. Proposed
the same day. Raised by httpserver's h2c gap to the Rust servers (its
`docs/rust-aspnet-benchmark.md`, 2026-12-06 on `hanan`: geometric mean of the h2c rows, Hyper 0.95 and Axum 0.90 of
httpserver's rate overall, but one worker at 4 connections answers `/small` at 54 979 a second against Hyper's 68 873).
**Scope:** `web_http2`'s `serve.cee` (how a stream's task is started, told of a reset and ended), and possibly one
CeeSafe ADR (§3.2) for a set's child to be cancelled by its number. No change to the API applications see, to HPACK, to
framing, or to Web ADR 0016's promise that a trap in a stream's handler ends that stream alone.

## 1. Context

### 1.1 What was measured

`hanan` (AMD Ryzen 5 PRO 3600, Debian 12, Linux 6.1), httpserver's bench with CeeSafe.Web `0fc930a` and ceesafec
0.95.54, one worker on CPU 0 against Hyper on one Tokio thread, `h2load -c 4 -m 1` on CPUs 3 and 4, `GET /small`
(13 bytes), 8 s after a 1 s warm-up:

| | Requests a second | CPU a request | User | Kernel | System calls a request |
|---|---:|---:|---:|---:|---:|
| httpserver | 54 979 | 21 µs | 9.1 µs | 11.9 µs | 1.37 |
| Hyper | 68 873 | 16 µs | 5.3 µs | 10.6 µs | 1.20 |

The kernel's share is near Hyper's; the gap is mostly user time, 3.8 µs of 9.1. `perf` sorted httpserver's user time
into what each request needs anyway and what serving it as an isolated task costs:

| Where | µs a request |
|---|---:|
| Tasks, scheduler, channels and isolation: `streamTask`, `startStream`, `ceesafe_async_start`, `cee_exec_tasks`, `cee_cancelled`, `cee_cancel_scope`, park and unpark, `Outgoing`'s `recvAsync`, `cee_resume_isolated`, `__sigsetjmp`, budgets | about 3.8 |
| HTTP/2 framing (`blockFragment`, `next`, the loop's `run`) | 1.4 |
| HPACK (encode, Huffman decode) | 1.0 |
| The allocator | 0.5 |
| The rest (the application, the exchange, the transport) | about 2.4 |

Hyper's whole user time is 5.3 µs. Without the first row, httpserver's would be about 5.3 µs too: per request, the
stream's task is the difference.

### 1.2 What a stream costs today

For each request, `startStream` and `streamTask`:

1. Create three channels, `body` (4 slots), `credit` (1) and `reset` (1), and five clones (one more of `credit`, for
   `replies`). Each is an allocation, and each clone and drop is a reference count.
2. Copy the connection's context into a `StreamContext`, with the peer's identity.
3. Start an isolated child (`set.trySpawnIsolated`): a frame, an isolation unit, a `sigsetjmp` at each resume
   (CeeSafe ADR 0175).
4. In the child, `Async.race` of the handler against `reset.recvAsync()`: two more child tasks and a join, only so that
   a `RST_STREAM` from the client cancels the handler wherever it waits.
5. The response, as one `Outgoing.Respond` message when it is small (Web ADR 0027 §2.2), and an `Outgoing.Done` with
   the kit; each message wakes the connection's loop.
6. On `Done`, `endLink` drops the link's channels.

So a request without a body costs four task starts (the stream, the race's two children, and the race's join), three
channels, and two messages. Hyper spawns one task, for a stream's service future, and a reset drops that future.

## 2. Options

### 2.1 Fewer channels

`credit`, `replies` and `reset` all carry one small number, and a stream waits for at most one of them at a time,
except that a reset must reach it whatever it waits for. One channel, `signals` (`u32`, 2 slots), would carry a grant,
a push's answer and a reset (`u32.max`), so a stream task's every wait on credit or a reply also sees a reset.

A request without a body (`hasBody` false, nearly every GET) needs no `body` channel: its exchange is told the body is
empty when it starts, and `deliver` has nothing to send. Then a GET costs one channel instead of three.

Saves two or three allocations, and three or four clones and drops, a request. To be measured; I expect 0.3 to 0.6 µs.

### 2.2 No race for the reset

The race exists only so a reset cancels the handler. Two ways without it:

- **(a) Cancel the child by its number.** `trySpawnIsolated` already returns the child's number (`Link.task`, kept for
  `Isolation.given`). If a set could cancel one child, `set.cancel(task)`, then `endLink` on a `RST_STREAM` would
  cancel the stream's task directly, which runs its cancellation at its current wait as a race's loser does today. No
  race, no `reset` channel. This needs a CeeSafe ADR (§3.2).
- **(b) Check `signals` at each of the exchange's waits.** With §2.1, a reset reaches a stream that waits for credit, a
  reply or its body. It does not reach one that waits on something of its own (a database, a timer, another service),
  which then runs on until it next writes, and only its write fails. That is a change in what a reset does, and
  handlers that wait long are exactly the ones a reset should stop.

(a) keeps today's behaviour; (b) gives part of it up. Removing the race saves three task starts and a join a request,
the larger part of §1.1's 3.8 µs by `perf`'s split (`AsyncRaceJoin`, the race's closures, `cee_cancel_scope` and
`cee_cancelled`, about 1.5 µs). To be measured.

### 2.3 A stream's context shared, not copied

`StreamContext` copies the peer's identity (a TLS client certificate's names) for each stream. The connection's
context could be put in an `Arc` once and cloned for each stream. Small on h2c, where the identity is empty; on TLS with
client certificates it is a copy a request. Worth doing with §2.1, not alone.

### 2.4 Not considered: streams without a task

Running a stream's handler in the connection's task, with no child, would remove all of §1.2 but would give up Web ADR
0016 §2.3 (a trap in a handler resets that stream alone) and would serialise the connection's streams behind one
another's waits. An option `Limits.h2InlineStreams` for trusted applications could be offered, as `App.runShared` is
for connections. I recommend not offering it: §2.1 and §2.2 keep isolation and, by §1.1, should close most of the gap.

## 3. Decision

### 3.1 In CeeSafe.Web, at once

§2.1 (one `signals` channel; no `body` channel for a request without one) and §2.3. No toolchain change.

### 3.2 With CeeSafe

A CeeSafe ADR (the next free number, 0319) for `TaskSet.cancel(number) -> bool`: cancels the set's child with that
number if it still runs, as the set's own cancellation would cancel it, and is false otherwise. The runtime knows a
child's number (it gives it to `Isolation.given` and `TaskCrash`). Then §2.2 (a) here, with the toolchain minimum moved
to the release that has it.

## 4. Consequences

- A request without a body starts one task and makes one channel, against four and three.
- A reset still cancels a stream's handler wherever it waits (§2.2 (a)). Until §3.2 lands, the race stays, on the
  `signals` channel.
- A stream that traps is reset as today: nothing in Web ADR 0016 §2.3 or 0027 §2.1 changes.

## 5. Tests

- `web_http2`'s existing stream tests: reset while the handler waits on credit, on its body, and on a timer of its own
  (the last is the one §2.2 (b) would fail); push answered and refused; a stream that traps.
- New: a GET with no body whose handler reads the body gets an empty one; a reset arrives after a grant on the same
  channel and is still seen; for §3.2, a reset while the handler sleeps ends it within one turn.
- The alloc and cancel sweeps over the HTTP/2 tests.
- Measured as §1.1, one worker, h2c `/small` at 4 connections, and the four-worker h2c rows at 16 and 128.

## 6. Questions for the owner

1. §3.1 now, in CeeSafe.Web alone? I recommend yes.
2. A CeeSafe ADR for `TaskSet.cancel(number)` (§3.2), so the race goes without changing what a reset does? I recommend
   yes, rather than §2.2 (b).
3. An opt-in inline mode without per-stream isolation (§2.4)? I recommend no, unless §3.1 and §3.2 leave most of the
   gap.

## 7. Implementation notes (§3.1, 2026-12-06)

- `credit` and `replies` were already one channel (`replies` was a clone of `credit`); the clone and the field are gone.
  `reset` cannot join it while the race waits on it: a channel with two waiting receivers would hand a grant to the
  race or a reset to `sendData`. It goes with the race, by §3.2.
- A request whose HEADERS end the stream has no body channel: `Link.body` and `StreamPort.body` are optional, the port
  starts `ended`, and `deliver` has nothing to send. Test: `a_request_without_a_body_reads_an_empty_one`.
- The connection's `StreamContext` is made once, in `run`, as an `Arc`, and cloned for each stream.
- Measured as §1.1 (one worker, h2c `/small`, 4 connections), three runs each, alternating: 54 380, 54 553 and 54 716
  a second before, 56 278, 55 025 and 55 005 after; +1.6 %, the low end of §2.1's estimate. The race (§2.2) is the
  larger part, and waits for §3.2.

## 8. Implementation notes (§3.2, 2026-12-06)

- CeeSafe ADR 0319 (accepted the same day) adds `TaskSet.cancel(number)`, released in ceesafec 0.95.59 (after 0.95.58, another
  session's), now the minimum.
- `streamTask` runs `serveStream` directly: no race, no `reset` channel. On a client's `RST_STREAM` (or a stream
  error), `run` cancels the stream's task by its number (`cancelStream`) before `endLink` drops its link. The other
  ends of a link (`Done`, the stream's own reset, a crash, a held body sent) come after its task has ended, and cancel
  nothing. A stream whose task could not be isolated (number 0) is not cancelled; it ends at its next wait for credit
  or body, whose channels `endLink` closes.
- Test: `a_reset_cancels_a_handler_waiting_on_its_own`. Stream 1's handler sleeps 10 s on a timer of its own and is
  reset; stream 3, 300 ms later, answers how many such handlers were cancelled: "1". Without the cancel it answers
  "0" (checked by removing it), since a reset stream's link goes and the connection's end, not the reset, would
  cancel it. The reset comes in the same read as the HEADERS, so the task is cancelled before it first runs: the
  interpreter's first model of ADR 0319 missed that case (the native runtime did not), and this test found it.
- Measured as §1.1, three runs each, alternating with §3.1 alone: 55 084, 55 656 and 55 159 a second with §3.1,
  56 704, 56 233 and 55 740 with §3.2 too: +1.7 %. From before this ADR (§7's first column), +3.1 % in all, 20 µs of CPU
  a request against 21. Less than §2.2's estimate: removing the race took its tasks out, but `perf` still shows the
  isolated task's start, its scheduling and the messages to the connection (`streamTask`, `cee_exec_tasks`,
  `cee_cancelled`) as the larger part of what is left. Hyper's 68 873 stays ahead; what remains is the cost of a task
  and its isolation per stream, which this ADR keeps by design (§2.4).
