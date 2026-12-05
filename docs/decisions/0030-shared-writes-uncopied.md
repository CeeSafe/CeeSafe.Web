# Web ADR 0030 — A streamed response's shared buffers are sent without a copy

**Status:** accepted 2026-12-05 (the owner: "I accept Web ADR 0030. Go ahead with your recommendation."): the three
questions of §5 as recommended. Proposed the same day. Builds on CeeSafe ADR 0314 (lib/std's `IoList`, a vectored send
of any number of parts, released in ceesafec 0.95.54, now main's minimum). Amends Web ADR 0026 for buffers
the exchange may keep. Raised by httpserver's HTTP/1.1 `/stream` gap against Hyper (its `docs/rust-aspnet-benchmark.md`,
2026-12-05: Hyper and Axum answer 1.54 to 1.60 times httpserver's rate at 16 and 128 connections).
**Scope:** `web_http`'s `Exchange` (one method, and what it keeps), `web_core`'s `Transport` (one method with a
default) and `Transports`, `web_transport`'s TCP and plain streams, and `Limits` (one field). No change to `write`,
`send`, `sendFile`, HTTP/2 and HTTP/3 framing, or isolated requests' relay.

## 1. Context

### 1.1 Where the time goes

`Exchange.write` takes a `Slice<u8>`, the handler's only until the call returns, so a streamed response's large writes
are copied into a 256 KiB vector and sent together (Web ADR 0026): the copy is what made `/stream` twice as fast as
sending each write, and it is now the cost that is left.

Measured on `hanan` (AMD Ryzen 5 PRO 3600, Debian 12, Linux 6.1): httpserver's bench with CeeSafe.Web `87c0b58` and
ceesafec 0.95.52, HTTP/1.1 `GET /stream` (1 MiB as 64 writes of the same 16 KiB piece, chunked), 16 connections,
`h2load --h1 -m 1`, 8 s after a 1 s warm-up. One worker on CPU 0 against Hyper on one Tokio thread, the load on CPUs 3
and 4: httpserver 2 430 a second, 461 µs of CPU a response; Hyper 2 990, 375 µs. `perf`: kernel time level (381 µs
against 364); httpserver's user time 78 µs against Hyper's 10, of which **63 µs is `memcpy`**, the 960 KiB of each
response copied into the gather vector. `strace -c`: about five sends a response each, so it is not the count of
system calls. On four workers (CPUs 0, 1, 6, 7: two cores and their SMT siblings) the copy costs more: 5 330 against
Hyper's 8 270.

Hyper does not copy: a body's frames are `Bytes`, counted references, which it queues and hands to `writev` together.

### 1.2 What a send without the copy gives

A probe in the bench (not this API): the handler wrote one 1 MiB buffer in slices of the size shown, with gathering
off, so each slice went out as one chunk, uncopied:

| How the 1 MiB goes out | 1 CPU | CPU a response | 4 CPUs |
|---|---:|---:|---:|
| Today: copied, 256 KiB a send | 2 430 | 461 µs | 5 330 |
| Uncopied, 96 KiB a send (`IoParts`' eight parts) | 2 348 | 478 µs | 6 570 |
| Uncopied, 256 KiB a send | 2 594 | 432 µs | 6 890 |
| Uncopied, one send of 1 MiB | **3 073** | **365 µs** | **7 440** |
| Hyper | 2 990 | 375 µs | 8 270 |

So the copy is worth about 20 % on one CPU and 40 % on four, and larger sends are worth more once nothing is copied:
holding references costs no memory of the exchange's own.

## 2. Decision

### 2.1 `Exchange.writeShared`

```ceesafe
/// Writes `piece` as body, keeping a reference to it rather than copying it (Web ADR 0030).
public async fn writeShared(borrow mut this, piece: Arc<Vector<u8>>) -> Result<void, HandlerError>;
```

- A handler that writes the same bytes again (a template, a cached file's pieces) or makes a buffer per write gives the
  exchange a counted reference: `Arc.clone` of a piece it keeps, or `Arc.create(v)` of a vector it is done with.
- **HTTP/1.1, not relayed, with content** (not HEAD, 204 or 304, as `gathers` says): the exchange keeps the reference
  (§2.2). Everywhere else, `writeShared(p)` is `write(p.get().view())`, the same bytes by today's path: an HTTP/2 or
  HTTP/3 stream's payloads cross to the connection's task as owned vectors (Web ADR 0024), and an isolated request's
  relay copies its writes into messages (Web ADR 0017). Either may take references in a later ADR.
- Framing, the declared length, trailers and errors are `write`'s.

### 2.2 What is kept, and when it goes

- The exchange keeps, in order, what is waiting: the gathered vector of copied writes (Web ADR 0026), if it holds
  anything, then the kept pieces. A `write` after kept pieces sends them first, so bytes never change order; a
  `writeShared` after copied writes keeps the gathered vector as the first part.
- They go when the kept bytes reach `Limits.keptBytes`, on `flush`, and at the response's end, in **one send**: the
  head if it was not sent, a chunk's size line, every part, the CRLF, as an `IoList` (CeeSafe ADR 0314), through
  `Transports.writeAllListWithin` and the write deadline. The kernel takes at most `IOV_MAX` parts a step; more go in
  more steps of the same send.
- `Limits.keptBytes`: **1 MiB** by default (1 048 576), measured in §1.2 as the best of the sizes tried. The pieces
  are the handler's, so the exchange holds only the references (a `Vector<Arc<Vector<u8>>>`, 8 bytes a piece) and the
  list it sends from. 0 sends each `writeShared` at once, uncopied.

### 2.3 `Transport.writeList`

```ceesafe
/// One step from `parts` after its first `skip` bytes, as `writeVectored` (Web ADR 0030).
async fn writeList(borrow mut this, parts: borrow IoList, skip: usize) -> Result<usize, NetError> { … }
```

A default method: it sends at most eight parts through `writeVectored`, a correct partial step for any transport (a
TLS transport copies into its records anyway). `TcpTransport` and `PlainStream` override it with lib/std's
`AsyncTcpStream.writeList`, so their step is one `sendmsg` of every part, up to `IOV_MAX`. `Transports` gains
`writeAllList` and `writeAllListWithin`, as for `IoParts`. No implementation needs to change.

### 2.4 What does not change

`write`, `send`, `sendFile`, `flush`'s meaning, Web ADR 0026's `gatherBytes` for copied writes, Web ADR 0029's
`streamGatherBytes`, HTTP/2 and HTTP/3, and isolated requests' relay.

## 3. Options weighed

- **A. `writeShared(Arc<Vector<u8>>)`, kept and sent uncopied (proposed).** The handler says the bytes may be kept;
  nothing else changes.
- **B. `writeOwned(Vector<u8>)` as well.** An owned vector the handler is done with. `Arc.create(v)` already says it,
  at one allocation, so one method is enough; a second can come if a measurement asks.
- **C. Keep copying, with a larger gather.** The copy is the cost (§1.1); a larger vector copies as much.
- **D. Lend the handler's slice across the send.** `write` would not return until its bytes are sent, one send a
  write: the 1 071-a-second row of today's measurements with gathering off.

## 4. Consequences and tests

- httpserver's bench `/stream` writes its piece with `writeShared(this.piece.clone())`, as Hyper's server writes
  `Bytes`: §1.2's "one send of 1 MiB" row is the expectation on one CPU.
- Tests (`web_http1`): a response of 64 shared 16 KiB pieces is one send of the whole chunk (the mock transport counts
  sends and parts), whole and in order; copied and shared writes interleaved keep their order; `keptBytes` 0 sends
  each at once; HEAD and 304 count without sending; `flush` sends what is kept; a declared length with shared pieces;
  trailers after them. `web_core`: `writeList`'s default over eight parts is a partial step that `writeAllList`
  completes. `web_http2`: `writeShared` gives the same frames as `write`.
- Requires ceesafec 0.95.54 (CeeSafe ADR 0314).

## 5. Questions for the owner

1. One method, `writeShared(Arc<Vector<u8>>)`, and not `writeOwned` as well (§3 B)? Recommended: one.
2. `Limits.keptBytes` 1 MiB by default (§2.2), to be confirmed by the implementation's measurement? Recommended: yes.
3. HTTP/2, HTTP/3 and isolated requests copy as today (§2.1), each for a later ADR if measured worth it? Recommended:
   yes.

## 6. Implementation (2026-12-05)

Implemented as §2 decided: `Exchange.writeShared`, `Limits.keptBytes` (1 048 576), `Transport.writeList` with its
default, `TcpTransport`'s and `PlainStream`'s overrides, and `Transports.writeAllList` and `writeAllListWithin`.
`sendKept` builds the `IoList` from `out` (the head and the chunk's size line), the gathered vector, `pending`, the
kept pieces and the CRLF, so whatever was written before the pieces goes in the same send. `sendPending` (which
`flush`, `finish` and `sendFile` call) sends kept pieces first, and a `write` after kept pieces sends them before its
own bytes. A status of 204 or 304 set after pieces were kept counts them without sending them, as `write` does.

Tests, with ceesafec 0.95.54:

- `web_http1` (44, from 42): `shared_pieces_go_in_one_send`: 64 shared 16 KiB pieces are the head and one 1 MiB
  chunk in one send, then the last chunk; with a declared length, one send in all; `keptBytes` 0, 64 sends; HEAD, the
  head alone and the next response after it. `shared_and_copied_writes_keep_their_order`: "ab", two pieces, "cd", a
  piece give chunks of 0x8002 and 0x4002 in order; a flush after two pieces sends a chunk of 32 KiB, as for gathered
  writes.
- `web_core` (29, from 28): `writeAllList` through the default `writeList` at every partial-step size from 1 to 27
  bytes, over 21 parts with empty ones among them.
- `web_http2` (67, from 66): `writeShared` on a stream gives `write`'s body in the same 16 DATA frames of 65 536 bytes.


Measured on `hanan` as in §1.1 (httpserver's bench built by ceesafec 0.95.54): A is httpserver's `main` (CeeSafe.Web
`87c0b58`, `/stream` copying its piece with `write`), B is this change with `/stream` writing one shared piece
(`writeShared(this.piece.clone())`). A and B interleaved, HTTP/1.1 `GET /stream`, responses a second:

| | A | B | Hyper |
|---|---|---|---:|
| 1 CPU, 16 connections | 2 455, 2 432, 2 423; 457 to 463 µs of CPU a response | **3 336, 3 330, 3 325; 336 to 337 µs** | 2 963; 379 µs |
| 1 CPU, 128 connections | 2 152 (519 µs); 2 277 | **3 336 (334 µs); 3 278** | 3 052 (367 µs) |
| 4 CPUs (0, 1, 6, 7), 16 connections | 5 445, 5 147 | **8 406, 8 614** | 8 237 |
| peak resident size, 1 CPU, 128 connections | 39.4 MB | **10.8 MB** | |

So `/stream` goes from 0.82 times Hyper's rate to 1.12 on one CPU, and from 0.64 to 1.03 on four. `keptBytes` stays
at 1 MiB, as §1.2's probe found: the whole response in one send.
