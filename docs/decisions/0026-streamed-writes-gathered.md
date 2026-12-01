# Web ADR 0026 — A streamed response's large writes are gathered before they are sent

**Status:** accepted 2026-12-01 (the owner: "I accept the ADR as written"): every question of §5 as
recommended. Raised by httpserver's benchmark against Rust's servers and ASP.NET Core
(httpserver's `docs/rust-aspnet-benchmark.md`), where Hyper, Axum and Actix Web answer `/stream` 1.8 to 2.4 times as
often as httpserver over HTTP/1.1. Implemented (§6).
**Scope:** `web_http`'s `Exchange` (`write`, `flush`, `finish`, the direct paths `sendDirect` and `streamDirect`),
`Limits` (one field), and `web_proxy`'s relay of a response body. HTTP/1.1, HTTP/2 and HTTP/3 alike.

## 1. Context

A handler that streams a large body writes it in pieces: httpserver's bench writes `/stream`'s 1 MiB as 64 writes
of 16 KiB, and `web_proxy` relays a backend's body as it reads it, 16 KiB at a time. Since Web ADR 0013 (HTTP/1.1)
and Web ADR 0024 §2.1 (HTTP/2 and HTTP/3), a write at least as large as the response buffer (`writeBufferBytes`,
16 KiB) goes out at once, uncopied: on HTTP/1.1 one `writev` of the chunk header, the piece and its CRLF; on a
multiplexed stream one round of `WantSend`, the credit back and `Data`. A write smaller than the buffer waits in it.

**Measured** on the Xeon D-2123IT, httpserver's bench at `main` (CeeSafe.Web 61209ba, ceesafec 0.95.41) and Hyper
1.12.0, each on one CPU (httpserver one worker, Tokio one thread), h2load on two others, 16 connections, HTTP/1.1
`/stream`:

| | httpserver | Hyper |
|---|---:|---:|
| Responses a second | 1 220 to 1 227 | 3 058 to 3 059 |
| Sends a response (`strace -c`) | 64 `sendmsg` | 5 `writev` |
| Kernel share of the CPU (`perf`) | 90 % | 97 % |
| Kernel time a response | 749 µs | 321 µs |

Both are bound by the kernel, and httpserver pays its whole path, TCP, the socket buffer and the firewall's rules
(`nft_do_chain`), once for each 16 KiB. Every `sendmsg` sent its whole piece (16 392 bytes: the piece and its chunk
framing), so these are not retries of a full socket. Hyper's body is a stream it polls while pieces are ready,
gathering them into one vectored write when the stream has no more for now.

**The experiment:** the same handler writing the same 1 MiB as four writes of 256 KiB (built by copying the piece
sixteen times into a vector, for each response): **2 160 to 2 304** responses a second, 4 `sendmsg` a response,
91 % kernel. The copy costs far less than the sends it saves.

## 2. Decision

### 2.1 Large writes are gathered, up to `gatherBytes`

`Limits` gains `gatherBytes: usize`, **256 KiB** by default; 0 keeps today's behaviour. A write that today goes out
at once (the buffer empty, at least its capacity to write) is instead copied into the exchange's gather vector, made
on its first use and at most `gatherBytes` long. While the gather vector holds anything, every write appends to it,
so the order of the body is kept.

The gathered bytes are sent:

- when a write would take them past `gatherBytes`: they and as much of that write as is left go out together, on
  HTTP/1.1 in one vectored write without copying the write (one chunk header for both);
- on `flush`, which today sends what waits in the buffer;
- when the response ends (`finish`), with its end.

So a 1 MiB body of 16 KiB writes goes out in four sends, not 64; a write larger than `gatherBytes` is still sent
without a copy (Web ADR 0013's case).

### 2.2 On HTTP/2 and HTTP/3, the gather vector is the payload

A multiplexed stream sends the gathered bytes as `sendDataOwned` sends a vector (Web ADR 0024 §2.2, §2.3): the vector
crosses to the connection as it is. `sendData` copies every piece it sends into a vector of its own to cross the
tasks, so gathering adds no copy there, and a 1 MiB body takes four rounds of messages, not 64. The exchange makes a
new gather vector for what follows.

### 2.3 The proxy flushes when its backend pauses

`web_proxy` relays a body in reads of 16 KiB. A read that comes back short means the backend has nothing more for now,
as a stream that returns pending does for Hyper: the relay then flushes, so a slow or event-like backend (a feed, a
long poll) is passed on as it comes, and a fast one is gathered. Today a short read waits in the buffer until it
fills; with this, it goes out at once, which is closer to what a proxy promises.

### 2.4 What does not change

- `write`'s contract: bytes wait until a buffer fills, `flush`, or the end. Today the buffer is `writeBufferBytes` for
  small writes and nothing for large ones; with this, `gatherBytes` for large ones. A handler that streams and then
  waits on something else, as Server-Sent Events do, calls `flush`, as `web_sse` does.
- An error writing to the client surfaces at the write, `flush` or `finish` that sends, as for buffered bytes today.
- HEAD, 204 and 304: counted, not sent, as now. A declared length still checked against what is written.
- An isolated HTTP/1.1 request's exchange (Web ADR 0017, `relayed`) keeps its buffered path, as in Web ADR 0024 §6.

### 2.5 Memory

At most `gatherBytes` a response that streams, for as long as it streams, and only for responses with writes as large
as the buffer. Under per-request isolation it is counted in the request's budget; on HTTP/2 the vector moves to the
connection as payload, as `sendOwned`'s does.

## 3. Options weighed

- **A. A larger write buffer** (`writeBufferBytes` 256 KiB). The simplest, but every connection holds it, idle or not:
  16 times the memory of each connection's buffers for a gain only streaming responses see.
- **B. `Exchange.writeOwned(Vector<u8>)`**, queuing owned pieces and writing them together, with no copy. Zero-copy,
  but every streaming handler must change, and a piece must be allocated for each write. Can come later beside this.
- **C. Send when the handler suspends**, as Hyper sends when its body stream is pending: no size to choose, and no
  `flush` needed. It needs CeeSafe's executor to run a hook before a task parks, a CeeSafe ADR; worth asking for there.
  This ADR's §2.1 is what can be done in CeeSafe.Web alone.
- **D. Keep sending at once.** Two and a half times the kernel's work for a streamed body.

## 4. Consequences and tests

- HTTP/1.1 `/stream` expected near the experiment's 2 160 to 2 304 a second on one CPU (from about 1 220); h2c
  `/stream` four rounds of messages a response, not 64 (measured in Web ADR 0027's context).
- Tests: bodies of 16 KiB writes totalling 1 MiB, and writes of 16 383, 16 384, 300 000 bytes and one of 1 MiB, whole
  and in order over HTTP/1.1 (chunked and with a declared length), h2c and HTTP/3; the number of sends counted through
  `web_transport`'s mock (4 for 1 MiB of 16 KiB writes); `flush` sends what is gathered; `gatherBytes` 0 behaves as
  today; HEAD and 204; a write past a declared length still refused; a client gone while bytes are gathered fails the
  next send; the proxy relaying a backend that writes 100 bytes every 50 ms passes each on within one read.
- Measured again with httpserver's bench: HTTP/1.1 and h2c `/stream` on one CPU and on four, before and after.

## 5. Questions for the owner

1. `gatherBytes` 256 KiB by default? Recommended: yes, the experiment's size; 0 turns it off.
2. The proxy's flush on a short read (§2.3) in this ADR? Recommended: yes; without it a slow backend's 16 KiB reads
   could wait for 256 KiB.
3. Ask CeeSafe for a hook before a task parks (§3 C), so `flush` is needed less? Recommended: yes, as a separate
   CeeSafe ADR, after this is measured.

## 6. Implementation and measurements (2026-12-01)

Implemented as §2 decided (`web_http`'s `exchange.cee` and `limits.cee`, `web_proxy`'s `proxy.cee`), with these
differences.

- **The proxy flushes on a short read only for a body without a declared length** (§2.3 said on every short read).
  On every one, a backend that declares 10 bytes, sends 4 and closes had its 4 bytes and the head sent at the short
  read, so the proxy could only end the client's connection where `web_proxy`'s test
  `a_short_upstream_body_before_the_head_is_502` expects a 502. Feeds, events and long polls stream chunked or until
  close; a declared length is a body of known size, gathered as any other. The short read is not flushed either when
  the body is known to have ended: `ClientResponse.ended()` (new, public) says so, at once for a declared length.
- **Over a stream, a gather vector filled exactly waits for the next write**, so the response's last payload carries
  END_STREAM (Web ADR 0024 §7) rather than an empty DATA frame after it; over HTTP/1.1 it is sent when full.
- **`send` does not gather.** A whole response in one call has nothing to gather with, so over HTTP/1.1, with
  nothing written before, its body goes out at once and uncopied (`writeWhole`), as Web ADR 0013 had it; over a
  stream it is Web ADR 0027 §2.2's one message. Found by measuring: when `send` gathered, HTTP/1.1 `/64k` (a 64 KiB
  `send`) fell from 68 239 to 74 529 responses a second to 35 237 to 54 368 with four workers, the vector's 256 KiB
  being allocated (and, past `malloc`'s mapping threshold, mapped and zeroed) for every response.
- **The vector takes its full size only at a second write**, when a response streams; a single large `write` costs an
  allocation of its own size. Side by side in one session, h2c and HTTP/1.1 `/stream` measured the same with the
  size taken at the first write and at the second (h2c at 16 connections 2 620 to 3 043 and 2 788 to 2 944).
- **Where it hooks in:** `sendPending` and `streamPending` send what is gathered first, so `flush`, `finish`,
  `sendFile` and a full buffer keep the body's order without each being changed; a response never sent counts what
  is gathered in the length `finish` declares.

Tests: `web_http1` 42 (from 40): 64 writes of 16 KiB go out as four chunks of 256 KiB in five sends (four, then the
last chunk), and with a declared length in four, where `gatherBytes` 0 gives 64 (the scripted transport records each
send); HEAD of the same sends the head alone; a `flush` sends what is gathered (two chunks of 32 KiB, the first at the
flush). `web_http2` 63 (from 62): 1 MiB written in 64 pieces arrives whole, in order and ended by its last DATA frame,
over an open window and over one of 1 000 bytes opened by WINDOW_UPDATEs. `web_proxy` 31 (from 30): a chunked backend
read 12 bytes at a time is passed on chunked as it came, where before it was held and sent with a length (the test fails
without the flush). Every other test of `web_http`, `web_http1`, `web_http2`, `web_http3`, `web_proxy`, `web_client`,
`web_sse`, `web_static` and `web_server` passes unchanged.

Measured on the Xeon, httpserver's bench (CeeSafe.Web 61209ba before, this branch after; ceesafec 0.95.41), the builds
alternated, two runs each, responses a second:

| | Before | After | Hyper |
|---|---:|---:|---:|
| One CPU, HTTP/1.1 `/stream`, 16 connections | 1 223, 1 228 | **2 130, 2 145** | 3 044, 3 052 |
| One CPU, h2c `/stream` | 956, 956 | **1 110, 1 128** | 1 386, 1 408 |
| One CPU, h2c `/small` (not affected) | 30 963, 31 102 | 30 736, 31 167 | 64 117, 66 621 |
| Four workers, HTTP/1.1 `/stream`, 16 connections | 2 717, 3 044 | **4 705, 5 723** | |
| Four workers, HTTP/1.1 `/stream`, 128 connections | 3 000, 3 006 | **4 733, 4 927** | |
| Four workers, h2c `/stream`, 16 and 128 connections | 2 609, 2 609; 2 118, 2 162 | 2 644, 2 767; 2 298, 2 422 | |

After `send` stopped gathering, four workers, HTTP/1.1: `/64k` 66 603 to 74 608 a second (CeeSafe.Web 61209ba 68 234
to 73 455), `/small`, `/4k` and `/json` within the runs' spread of 61209ba's; `/stream` 4 630 to 6 343 at 16
connections and 4 829 to 5 008 at 128.

`sendmsg` a response, HTTP/1.1 `/stream` (`strace -c`): **4**, from 64. In httpserver's benchmark against Rust's
servers, those served HTTP/1.1 `/stream` at 5 394 to 7 412 a second with four CPUs. The h2c gain is smaller: a
stream's payloads still cross to the connection in messages, Web ADR 0027's subject.
