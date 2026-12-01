# Web ADR 0024 — An HTTP/2 response body goes out with one copy, not three

**Status:** accepted 2026-12-01 (the owner: "Yes, I accept the ADRs as written. Go ahead"): every question of §5 as
recommended. Raised by httpserver's benchmark against Elixir on the Xeon (its
`docs/elixir-benchmark.md`, "With ceesafec 0.95.38"), where h2c `/64k` at 128 connections is the one route at which
httpserver only matches Bandit. **Amended** 2026-12-01 (§7, the owner: "4 frames + end with body"): `send` and
`sendOwned` end the stream with the body's last DATA frame.
**Scope:** `web_http`'s `Exchange` (`write` on a multiplexed stream), `web_http2`'s stream port (`sendData`), its
engine (`H2Connection.sendData`, `output`) and its serving loop (`writeOutput`); the same for `web_http3` where its
engine buffers alike (§2.4). No public API change except the optional `Exchange.sendOwned` of §2.3.

## 1. Context

A response body sent with `exchange.send(status, body)` on an HTTP/2 stream is copied three times in user space
before the kernel copies it into the socket:

1. `Exchange.write` appends it to the exchange's `pending` buffer (`exchange.cee`, `pending.append`), a piece of the
   buffer's capacity at a time: HTTP/1.1 skips this for a body larger than the buffer (`sendDirect`, Web ADR 0013), a
   multiplexed stream never does.
2. `streamPending` hands `pending` to the stream port, whose `sendData` copies each granted piece into a `Vector` of
   its own (`serve.cee`, `chunk.extend`) to send it to the connection's task in an `Outgoing.Data` message: the
   bytes must be owned to cross the tasks, and, under isolated streams (Web ADR 0016 §2.3), the units.
3. The connection's engine copies the piece into its output buffer after the DATA frame's header (`connection.cee`,
   `out.extend(bytes)`), and `writeOutput` writes the buffer.

Each piece also costs three messages: `WantSend`, the credit back, and `Data`.

**Measured** (httpserver's bench, CeeSafe.Web `bbf01c4`, ceesafec 0.95.38, four workers on two cores and their
hyperthreads, h2load on the other four, `/64k` over h2c at 128 connections, `-m 1`): 21 742
responses a second (h2load: 1.31 GB/s), against Bandit's 21 365, and 66 785 over HTTP/1.1 on the same route. `perf` on the workers: `memmove` 12.0 % of
the samples, the kernel's own copy (`rep_movs_alternative`) 4.3 %, zeroing fresh pages (`clear_page_erms`) 3.7 %; the
DWARF call graph puts the user-space copies under `Exchange.sendPending` / `streamPending`, `StreamPort.sendData`
and `OwnedBuffer.append`.

## 2. Decision

### 2.1 A multiplexed stream sends a large body without `pending`

`Exchange.write` on a multiplexed stream, with `pending` empty and at least `pending`'s capacity left to write, sends
the head if it is not sent and gives the bytes to `stream.sendData` directly, as HTTP/1.1's `sendDirect` does. Copy 1
is gone, and a body larger than the buffer is no longer cut into the buffer's pieces, each a round of messages.

### 2.2 The engine keeps a DATA frame's payload as it came

`H2Connection` gains `sendDataOwned(id, bytes: Vector<u8>, end)`: it writes the frame's header into `out` as today
and keeps the vector as the frame's payload in a queue of parts. `output()` gives the parts in order (`IoParts`:
`out`'s pieces and the payloads between them), and `writeOutput` writes them with `writeVectored`, which every
`Transport` has (Web ADR 0013). The serving loop's `Outgoing.Data` calls it with the message's vector. Copy 3 is gone;
the engine stays sans-I/O (Web ADR 0004): it owns its parts and says what to write. `sendData(id, Slice, end)` stays
for callers with a slice, and copies as today.

### 2.3 An owned body can move all the way (optional)

`Exchange.sendOwned(status, body: Vector<u8>)` gives the body away: on a multiplexed stream whose window covers it,
the vector goes in one `Outgoing.Data` without a copy; past the window it is cut as today. On HTTP/1.1 it is
`send(status, body.view())`. A handler that builds its body (JSON, a page) then sends it with no copy in user space.

### 2.4 HTTP/3

`web_http3` gives a stream's data to ngtcp2 and nghttp3 through their own buffers; §2.1 applies as is, §2.2 only where
its engine copies into a buffer of its own before the library. To be checked in its code, and measured.

## 3. Options weighed

- **A. Only §2.1.** One copy and its rounds of messages gone, no engine change. The smallest step; §2.2 is the larger
  share for a body whose window is open.
- **B. A shared ring between a stream and its connection** instead of owned vectors. Fewer allocations, but a ring
  crossing isolated units needs `unsafe` and a protocol; owned vectors already move across them.
- **C. Fewer messages: send `Data` without `WantSend`** when the stream's window is known to cover it. Saves two
  messages a piece; needs the port to track the window the connection grants. A later ADR, if the profile after this
  one points at the messages.

## 4. Consequences and tests

- A body goes out with one copy in user space (into the vector that crosses to the connection), none with
  `sendOwned`.
- Tests: `web_http2`'s tests unchanged; new: a 1 MiB body over a window of 16 KiB and over an open window, both whole
  and in order; a body exactly the buffer's capacity, one byte more, one byte less; HEAD and 204 with `write` still
  counted and not sent; a stream reset while its payload waits in the engine's queue drops the payload (RFC 9113
  §5.4.2), as `sendData` drops it today. h2spec passes.
- Measured again with httpserver's bench: h2c `/64k` and `/stream` at 16 and 128 connections, and the `memmove`
  share, before and after.

## 5. Questions for the owner

1. §2.1 and §2.2 together? Recommended: yes; §2.1 alone leaves the larger copy.
2. `Exchange.sendOwned` (§2.3) now, or when a handler asks? Recommended: now; httpserver's `Reply` would use it.
3. HTTP/3 (§2.4) in this ADR or its own? Recommended: checked here, changed in its own if its engine copies.

## 6. Implementation and measurements (2026-12-01)

Implemented as §2 decided, with these differences.

- **The grant was one frame.** The serving loop granted a stream at most one frame (`grant`, 16 384 bytes at the
  default SETTINGS_MAX_FRAME_SIZE), so every piece of a body was a copy and three messages, and §2.3's "one grant
  covers the body" would only have held for bodies of one frame. The engine now frames an owned payload itself
  (`H2Connection.sendDataOwned`: up to `windowAllowance(id)`, cut into frames of at most the peer's maximum, each
  header in the output buffer and each piece of the payload a part of the output), and `grant` gives up to
  `GRANT_FRAMES` (4) frames at once: 64 KiB at the default size, one copy and three messages for what took four. Four,
  not the whole window, so that one stream does not take a turn of the connection from the others.
- **Small payloads are still copied** (`OWNED_PAYLOAD`, 16 384 bytes): below it a part of its own would cost a
  system call more than the copy saves.
- **An isolated HTTP/1.1 request's exchange** (Web ADR 0017, `relayed`) is multiplexed too, but keeps the buffered
  path: its connection frames what it relays as HTTP/1.1 chunks, and `web_http1`'s test of a large undeclared
  response pins those chunks. §2.1 and §2.3 apply to HTTP/2 and HTTP/3 streams.
- **HTTP/3 (§2.4):** §2.1 applies as is (the exchange writes to the stream at once); its engine hands data to nghttp3
  and was not changed.
- **`writeOutput`** writes the parts in vectored writes of up to eight (`IoParts`), each through
  `Transports.writeAllVectoredWithin`.

Tests (`web_http2`, 61, from 56): an owned payload of 40 000 bytes is framed in place (7 parts: three headers and
three pieces; frames 16 384, 16 384 and 7 232; a payload past the window refused; a small one copied); bodies of
16 383, 16 384, 16 385 and 60 000 bytes through `send` and `sendOwned`, whole and in order; 1 MiB over an open
window and over a window of 1 000 opened by WINDOW_UPDATEs; HEAD and 204 bodies written whole, counted and not
sent; a stream reset before its body, with the next stream answered. Every frame within 16 384 bytes in each. The
whole repository's tests (`tools/run_tests.py`): 26 runs passed, natively and interpreted, 2 skipped (C).

Measured on the Xeon (httpserver's bench, four workers on CPUs 0, 1, 4, 5, h2load on the others, 128 connections,
10 s after a 1 s warm-up, the build before and after alternated, two runs each, ceesafec built from CeeSafe's branch
of ADRs 0289 and 0290 for both): h2c `/64k` 22 014 to 22 247 responses a second before, **31 198 to 31 243** after
(+41 %; Bandit 21 365 in httpserver's last run); h2c `/stream` (1 MiB) 1 737 to 1 758 before, **2 132 to 2 154**
after (+22 %; Bandit 1 356).

## 7. Amendment: a whole body ends its stream (2026-12-01)

httpserver's benchmark against Bandit, run again on the Xeon with the released ceesafec 0.95.41 and CeeSafe.Web at
8b76973 (its `bench/elixir/results/2026-12-01-rq-0541/`), showed §6's four-frame grant cost h2c `/64k` on one
connection 22 to 25 % (5 582 responses a second, from 7 404), while it gained at 16 and 128 connections.

**What it was not.** Not the socket's send buffer: `strace` of the worker showed every 64 KiB write taken whole (one
`sendmsg` of 65 584 bytes, eight parts), no partial write and no wait for room. A grant of one frame for a stream's
first grant and four after it (a ramp) did not bring it back either (5 676 to 6 716). With one frame at a time the
server copies the next piece while the client parses the last; with four, the client waits for all 64 KiB. On one
connection that overlap is the difference; with more connections the other streams fill it.

**What the traces also showed.** Each response ended with a DATA frame of its own, empty, with END_STREAM: `send`
wrote the body and `finish`, after the handler returned, ended the stream, one more message to the connection's task
and one more system call (`sendmsg` of 9 bytes) a response.

**Decision.** `Exchange.send` and `sendOwned`, over an HTTP/2 or HTTP/3 stream that is not relayed (Web ADR 0017),
with nothing sent or buffered, no trailers, content allowed (not HEAD, not 1xx, 204 or 304) and a body at least as
large as the response buffer, send the head and the body with END_STREAM on its last DATA frame, and the response is
done. Smaller bodies already ended so (they wait in the buffer, and `finish` sends them with the end). Consequences:
trailers must be added before such a `send` (a `trailer` after it is `Internal`, as is a `write`: the response has
ended); over HTTP/1.1 nothing changes. The grant stays four frames.

**Tests** (`web_http2`, 62, from 61): bodies of 16 383, 16 384, 16 385 and 60 000 bytes and 1 MiB through `send` and
`sendOwned` now also have no empty DATA frame (the end rides the last one); a `trailer` after a `send` of 20 000
bytes is refused, the response whole, with one head and no reset. The three fail against the code before.

**Measured** (the Xeon, httpserver's bench, four workers on CPUs 0, 1, 4, 5, h2load on 2, 3, 6, 7, 6 s after a 1 s
warm-up, the builds alternated, two runs each), responses a second, §6 against this amendment:

| h2c route | Connections | §6 (grant 4) | Ends with its body |
|---|---|---|---|
| `/64k` | 1 | 6 393, 5 217 | 5 016, 5 111 |
| `/64k` | 16 | 30 391, 33 712 | **40 415, 39 596** |
| `/64k` | 128 | 26 944, 27 145 | **32 684, 33 789** |
| `/4k` | 128 | 67 030, 69 408 | 68 808, 68 315 |
| `/stream` (1 MiB) | 128 | 2 115, 2 135 | 2 136, 2 128 |

`/64k` at 128 connections: +23 % over §6 and +50 % over the 22 014 to 22 247 before this ADR (Bandit 21 153). `/4k`
(below the buffer) and `/stream` (written in pieces) do not take the new path and do not move. One connection stays
where §6 left it, within that row's noise, and 25 to 35 % below a grant of one frame (7 827 to 7 950 in the same
session): the price of the four-frame grant, accepted.
