# Web ADR 0027 — A turn of the HTTP/2 serving loop is one wait, and a whole response one message

**Status:** accepted 2026-12-01 (the owner: "I accept the ADR as written"): every question of §5 as
recommended. Raised by httpserver's benchmark against Rust's servers and ASP.NET Core
(httpserver's `docs/rust-aspnet-benchmark.md`), where Hyper, Axum and Actix Web answer 1.38 to 1.46 times as many h2c
requests as httpserver. Implemented (§6): §2.1 and §2.2; §2.3 tried and not kept.
**Scope:** `web_http2`'s serving loop (`serve.cee`: `run`, `wake`, `quietWake`, `crashOrTimer`, `handle`, `Link`) and
its stream port (`StreamPort`, `Outgoing`), and `web_http`'s `Exchange.finish` on a multiplexed stream. No public API
change.

## 1. Context

**Measured** on the Xeon D-2123IT, httpserver's bench at `main` (CeeSafe.Web 61209ba, ceesafec 0.95.41) and Hyper
1.12.0, each on one CPU (httpserver one worker, Tokio one thread), h2load on two others, 16 connections, h2c:

| Responses a second | httpserver | Hyper |
|---|---:|---:|
| `/small` | 30 532 to 31 216 | 66 342 to 66 545 |
| `/4k` | 26 919 to 27 048 | 60 417 to 62 131 |
| `/stream` (1 MiB) | 946 to 953 | 1 384 to 1 400 |

On `/small` both make the same system calls, one read and one send a request (`strace -c`), and spend the same time in
the kernel, 9.9 and 9.6 µs a request (`perf`, the kernel's share of a CPU kept busy, over the rate). The difference is
user space: **22 µs a request for httpserver, 5.4 for Hyper**. Of httpserver's, by symbol: the executor and its
futures (`cee_exec_loop`, races' `decide` and `settle`, `quietWake`, `crashOrTimer`, cancel scopes, starting async
frames) 5.9 µs, the connection's code and framing 4.5 µs, channels 2.2 µs, allocation 2.1 µs, budgets and isolation
1.3 µs, HPACK 0.8 µs.

Counted with uprobes on the bench, a `/small` request costs:

- **six turns of the serving loop**, each a wait built of three races: the socket's read against `quietWake`, itself
  a race of the stream messages' channel against `crashOrTimer`, itself a race of the crashes' channel against a
  timer, each with two children and a vector of what woke it;
- **three messages from the stream's task** (`post`: `Head`, `WantSend`, `Data`), the credit sent back, and `Done`;
- 20 async frames started and 37 task resumes.

Spawning streams as ordinary tasks instead of isolated ones (Web ADR 0016 §2.3) gained 4 % on `/small` and 10 % on
`/4k`: isolation is not where the time goes. Web ADR 0024 §3 C foresaw the messages ("a later ADR, if the profile
after this one points at the messages"). Web ADR 0022 is a warning as well as a precedent: an isolated HTTP/1.1
request's three messages became one and gained 1 to 6 %, the rest being the task itself. So this ADR changes the turn
first and the messages second, and measures each.

## 2. Decision

### 2.1 A turn is one wait

- **Crashes come with the messages.** A task the connection keeps for its lifetime takes each `TaskCrash` from the
  crashes' channel (`Isolation.watch` delivers there, and only there) and posts `Outgoing.Crashed(crash)` to the
  messages' channel. It is idle until a stream traps. The order Web ADR 0017 §2.6 needs, what a stream posted before
  it trapped first, holds: those messages are in the channel before the trap is delivered to the watch, and the
  channel keeps its order.
- **The timer is the wait's deadline.** The turn waits once: when it reads, `Async.race` of the socket's read and the
  messages' `recvAsync`, under `Async.timeout` for the loop's timer (idle, ping, the 10 ms cap while DATA is awaited);
  when it does not read, the messages' `recvAsync` under the timeout alone. `quietWake` and `crashOrTimer` go.
- **What woke it** goes to a vector the connection keeps and clears, not one made each turn.

From three races, six children and up to three vectors a turn, to at most one race and no allocation. Before the wait,
the loop takes everything already queued (`tryRecv`), as now.

### 2.2 A whole response is one message

When `Exchange.finish` ends a response whose body it holds whole (the buffer, after the handler returned), and when
`send` or `sendOwned` ends the stream with the body (Web ADR 0024 §7), the stream's task posts one
`Outgoing.Respond(id, head, body, end)`: the head and the body as an owned vector. The connection sends the HEADERS
and as much DATA as the stream's and the connection's windows allow, and keeps the rest on the stream's `Link`, sent as
WINDOW_UPDATEs open them; a reset drops it (RFC 9113 §5.4.2). There is no `WantSend` and no credit for it.

The connection then holds what the windows hold back, up to the body's size; the body was already whole in the
stream's memory, and moves, so no more memory is used than now. A body that streams in pieces keeps `WantSend` and
credit, which is the backpressure a handler that writes more than it holds needs.

With §2.1's turn, a small request is then: HEADERS read, `Respond`, `Done`; three turns at most, from six.

### 2.3 `Done` carries the response (to measure)

The stream's task could keep the `Respond` and send it with its kit in `Done`, one message, as Web ADR 0022 does for
HTTP/1.1. It saves one turn more, and the response waits until the handler's task ends. Implemented behind §2.2 and
kept only if it measures as a gain.

## 3. Options weighed

- **A. A CeeSafe wait on several channels at once**, without spawning children, which every server loop would use. A
  CeeSafe ADR; §2.1 does what CeeSafe.Web can do with what CeeSafe has, and its numbers would show what that ADR is
  worth.
- **B. A reader task feeding one channel**: the socket read in a task of its own, posting what it reads, so the loop
  only ever awaits one channel and races nothing. A copy of the input and a task switch a read; a larger change to the
  loop than §2.1, kept for if §2.1 is not enough.
- **C. Streams writing into the connection's state**, as the `h2` crate's streams share its state under a lock. No
  messages at all, but the state would cross isolated units (Web ADR 0016), which needs `unsafe` and a protocol.
- **D. Only §2.2.** Web ADR 0022 suggests the messages alone give little.

## 4. Consequences and tests

- Expected: fewer turns and frames a request; how much of the 16.6 µs a request this recovers is what the
  implementation measures, §2.1 and §2.2 separately.
- Tests: `web_http2`'s tests unchanged, h2spec passing; a stream that traps after posting its head still resets, and
  one that traps before is answered 500 (Web ADR 0017 §2.6) with crashes now among the messages; a whole response over
  a window of 1 000 bytes, then WINDOW_UPDATEs, whole and in order; a stream reset while its response waits on the
  link, dropped, the next stream answered; HEAD and 204; trailers still a HEADERS after the DATA; the idle timeout and
  the ping still on time with the timer as the deadline.
- Measured with httpserver's bench on one CPU against Hyper: h2c `/small`, `/4k` and `/stream`; the turns, messages,
  frames and resumes a request counted with uprobes, before and after each of §2.1 and §2.2.

## 5. Questions for the owner

1. §2.1 and §2.2 together, measured one after the other? Recommended: yes.
2. §2.3 (the response in `Done`)? Recommended: tried after §2.2, kept only if it gains.
3. Ask CeeSafe for a wait on several channels (§3 A)? Recommended: after this is measured, with its numbers.

## 6. Implementation and measurements (2026-12-01)

Implemented as §2.1 and §2.2 decided (`web_http2`'s `serve.cee`, `web_http`'s `exchange.cee` and `stream.cee`), on
Web ADR 0026's branch.

- **§2.1:** `forwardCrashes`, spawned in the connection's set beside `Isolation.watch`, posts `Outgoing.Crashed`;
  `handle` treats it in the order the channel gives. `wake` races the read against `message` under `Async.timeout`
  (`NetError.TimedOut` as its value; a late `Ok` is kept, so a message or bytes taken as the time ran out are not
  lost), into a vector the loop keeps. `quietWake`, `crashOrTimer` and `keep` are gone.
- **§2.2:** `StreamSink.respond(fields, body, end)`, whose default is `sendHead` then `sendDataOwned`, so HTTP/3 and an
  isolated HTTP/1.1 request's relay (and Web ADR 0022's one message there) are as before; HTTP/2's port posts
  `Outgoing.Respond`. `Exchange` builds the head's fields apart from sending them (`streamFields`) and uses `respond`
  in `finish` (a response never sent, its body whole in the buffer or gathered, no trailers) and in `send` and
  `sendOwned` when they end the stream (Web ADR 0024 §7). The connection sends HEADERS, then the body as one owned
  payload if the windows take it whole, else frames up to the windows; the rest waits on the `Link`
  (`held`, `heldAt`, `heldEnd`) and goes as `WindowOpened` events come (`pushAllHeld`); `Done` leaves the link until
  its body is out (`finished`); a reset or a crash drops it with the link.
- **§2.3 was tried and not kept.** The port held its `Respond` and the stream's task posted it just before `Done`, so
  both came in one turn: on one CPU `/small` 38 695 to 38 909 a second against 40 159 to 40 654 without it, `/json`
  36 525 to 36 799 against 38 231 to 38 267, `/4k` within the runs' spread; holding the response until the task ends
  costs more than the turn it saves. Only on the experiment's copy; the branch does not have it.

Tests: `web_http2` 65 (from 63, Web ADR 0026 included): a whole response over a window of 1 000 bytes opened by
WINDOW_UPDATEs (1 MiB by `send`, 16 383 bytes from the buffer) arrives whole, in order and ended; a held response is
dropped on reset (no more than the window sent) and the next stream answered. Every other test of `web_http2`,
among them the streams that trap before and after their head (Web ADR 0017 §2.6), and of `web_http`, `web_http1`,
`web_http3`, `web_proxy`, `web_client`, `web_sse`, `web_static`, `web_server` and `web_ws` passes unchanged.

Counted with uprobes on httpserver's bench, h2c `/small`, a request: messages from the stream's task 1 (`Respond`;
`Done` besides), from 3 and the credit back; waits (`message`) 2.8, from 6 turns of three races; async frames
started 12, from 20; task resumes 23.5, from 37.

Measured on the Xeon (httpserver's bench, ceesafec 0.95.41, the builds alternated, two runs each), responses a
second. One CPU, 16 connections, h2c:

| | Before (Web ADR 0026) | §2.1 | §2.1 and §2.2 | Hyper |
|---|---:|---:|---:|---:|
| `/small` | 30 713, 31 087 | 31 943, 32 061 | **40 620, 40 680** | 64 117, 66 621 |
| `/4k` | 28 989, 29 219 | 29 744, 30 000 | **37 238, 37 439** | 60 417, 62 131 |
| `/json` | 29 734, 29 909 | 30 613, 30 662 | **38 296, 38 324** | |

Four workers, h2c, CeeSafe.Web 61209ba against this branch (Web ADRs 0026 and 0027):

| Route | 16 connections, before | after | 128 connections, before | after |
|---|---:|---:|---:|---:|
| `/small` | 68 974, 73 828 | **93 410, 93 491** | 75 492, 75 649 | **97 146, 97 640** |
| `/4k` | 66 386, 70 993 | **87 993, 88 384** | 65 696, 68 221 | **86 786, 88 276** |
| `/64k` | 42 706, 44 209 | 48 080, 49 874 | 33 910, 35 682 | 39 675, 40 777 |
| `/stream` | 2 609, 2 626 | 3 246, 3 303 | 2 115, 2 124 | 2 478, 2 548 |
| `/json` | 62 006, 69 049 | 77 513, 78 688 | 71 087, 72 340 | **91 981, 92 064** |
| `/echo` | 63 494, 66 434 | 80 614, 81 241 | 65 534, 66 056 | 82 537, 82 753 |

In httpserver's benchmark against Rust's servers, Hyper, Axum and Actix Web answered 103 000 to 137 000 small h2c
responses a second at 16 and 128 connections: the gap is narrower, not closed. What is left per request is the
stream's task itself (its spawn, isolation and resumes) and the turns that remain; §3 A (a CeeSafe wait on several
channels) and §3 B (a reader task) are the next steps, to be weighed with a profile taken after this.

## 7. The profile after it, and messages kept small (2026-12-04)

The profile §6 called for, taken on the Xeon with httpserver's bench at CeeSafe.Web c19fd78, built with the released
ceesafec 0.95.48, one worker on one CPU, h2load on two others, 16 connections, h2c `/small` (`perf` and uprobes):

- **The rate:** httpserver 39 231 to 40 147 a second, Hyper 65 565 to 67 319. A request costs httpserver 25.5 µs of
  CPU, 10.4 of it in the kernel and 15.1 in user space; Hyper 15.3 µs, 9.9 and 5.4. The kernel's share is level; the
  difference is user space, 9.7 µs a request (22 µs before this ADR, §1).
- **Counted a request:** 16 isolated resumes and 29 stack switches (`cee_slice_switch`), 24 reads of the clock, 9
  async frames started, 8.6 budget retains, 7 to 8 allocations, 6 channel receives; 0.66 reads and 0.66 sends.
- **Isolation, polls and the slice:** the slice off (`CW_RUN_SLICE_MS=0`) gives 10 % more, the streams in plain tasks
  (`CW_ISOLATED=0`) 16 %, a build without polls 16 %, all three 19 % (46 800 to 47 000 a second). Even then user
  space is 12.2 µs a request against Hyper's 5.4.
- **Values moved whole:** most of `run`'s own time was `rep movsq` and `rep stos` of 560, 568 and 272 bytes. `Outgoing`
  was 264 bytes and `Wake` 272, because `Done` carried the stream's `StreamKit` (248 bytes) inline, and every message is
  moved through the channel, `Result`, `Raced`, `woke`'s push and its `remove(0)`.

**Changed:** `Done` carries a `Box<StreamKit>`, and the connection keeps its kits boxed (`makeKit`): `Outgoing` is 104 bytes and `Wake` 112, so a kit's box is
made once and goes back and forth with it; `kitBytes` counts the box too (`KIT_BOX_BYTES`). No allocation is added to
a request. `web_http2`'s 65 tests pass unchanged.

Measured (the builds alternated, two runs each), responses a second, h2c:

| | Before | Kit boxed |
|---|---:|---:|
| One CPU, 16 connections, `/small` | 40 395, 40 533 | **44 539, 44 734** |
| One CPU, 16 connections, `/4k` | 37 146, 37 225 | **40 813, 41 144** |
| One CPU, 16 connections, `/json` | 37 861, 38 389 | **41 586, 41 722** |
| Four workers, 16 connections, `/small` | 83 265, 91 665 | **97 410, 98 326** |
| Four workers, 128 connections, `/small` | 96 905, 97 474 | **106 256, 107 416** |
| Four workers, 128 connections, `/json` | 91 541, 91 654 | **100 443, 101 312** |

Hyper on the same four CPUs: 125 727 and 143 728 for `/small` at 16 and 128 connections, from 1.37 and 1.47 times
httpserver's rate to 1.28 and 1.34.

What is left in user space is spread thin: the serving loop's own code, which still zeroes temporaries of 112 to 600
bytes on each resume (ceesafec's code for an async function's locals), races and cancel scopes, channels, allocation,
HPACK, and the clock read on each isolated resume (CeeSafe ADR 0193). §3 A and §3 B remain the options for the turns.
