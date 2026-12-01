# Web ADR 0027 — A turn of the HTTP/2 serving loop is one wait, and a whole response one message

**Status:** accepted 2026-12-01 (the owner: "I accept the ADR as written"): every question of §5 as
recommended. Raised by httpserver's benchmark against Rust's servers and ASP.NET Core
(httpserver's `docs/rust-aspnet-benchmark.md`), where Hyper, Axum and Actix Web answer 1.38 to 1.46 times as many h2c
requests as httpserver.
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
