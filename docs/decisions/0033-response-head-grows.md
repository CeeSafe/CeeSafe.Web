# Web ADR 0033 — A response head starts at 4 KiB and grows on need, up to `Limits.maxResponseFieldBytes`

**Status:** accepted 2026-12-17 (the owner: "Accept as proposed"): the five questions of §6 as recommended. Proposed
the same day. Raised by the Laravel port's gap list (`CEESAFE_GAPS.md`, "CeeSafe.Web": a response's head has a fixed
4,096 bytes for its fields). Amends Web ADR 0003 amendment 2 (the head's buffer), within Web ADR 0001 §3.1 (buffers
grow only when asked) and Web ADR 0015's "lazy and small buffers".
**Scope:** `web_http`'s `ResponseHead` (`response.cee`), `Limits` (`limits.cee`) and `Exchange`'s head path
(`exchange.cee`); where the drivers make heads: `web_http1`'s `serve.cee` and `isolated.cee`, `web_http2`'s
`serve.cee`, `web_http3`'s `server.cee`. No change to the wire format, to request limits, or to field validation.

## 1. Context

### 1.1 The gap

Laravel's `SESSION_DRIVER=cookie` keeps the whole session in one encrypted cookie, which browsers take up to 4,096
bytes of name and value (RFC 6265 §6.1's minimum, and what Chrome, Firefox and Safari keep). The same response sets the
session's id cookie and `XSRF-TOKEN` (about 300 to 400 bytes each, encrypted), often a `remember_web_*` cookie, and the
usual `content-type`, `cache-control` and so on. A logged-in Laravel response's fields come to 5 to 6 KiB; more with
several cookies. Today such a response cannot be sent: the port reports a cookie that does not fit and drops it, so a
cookie session has less room than in Laravel for Rust (whose Hyper has no limit on a response's fields).

### 1.2 Where the limit lives

The head's fields live in one `OwnedBuffer` of a fixed capacity given to `ResponseHead.create(capacity)`
(`packages/web_http/src/response.cee:26`). `add` refuses a field that does not fit its spare bytes with
`FieldError.TooLarge` (`response.cee:66`), and `Exchange.header` turns every `FieldError` into `HandlerError.Internal`
(`packages/web_http/src/exchange.cee:521-529`). Every driver makes its heads with a literal 4,096:

| Where | What |
|---|---|
| `packages/web_http1/src/serve.cee:47` | the connection's head, HTTP/1.1 |
| `packages/web_http1/src/isolated.cee:181` | the connection's head when requests are isolated (Web ADR 0017); a relayed head is applied to it field by field (`applyHead`, `isolated.cee:692`) |
| `packages/web_http1/src/isolated.cee:81`, `:103` | each request kit's head (`RESPONSE_HEAD_BYTES`), also counted in `kitBytes` (`:99`) for `Isolation.given` (Web ADR 0025) |
| `packages/web_http2/src/serve.cee:54`, `:77` | each stream kit's head (`RESPONSE_HEAD_BYTES`), counted in `kitBytes` (`:59`); up to `KITS_KEPT` (16) kits are kept per connection |
| `packages/web_http3/src/server.cee:1025` | each stream's head, made per stream |

HTTP/2 and HTTP/3 turn the head's fields into a `HeaderBlock` (`Exchange.streamFields`, `exchange.cee:1164`), which is
sized from them; HPACK's encoder already splits a block into HEADERS and CONTINUATION frames
(`web_http2/src/frame.cee:196`), so only the `ResponseHead` limits them. HTTP/1.1 has a second, implicit limit: the
head is encoded into the connection's `out` buffer (`Encoder.head`, `encode.cee:60`), and a head that does not fit an empty `out`
(`writeBufferBytes`, 16 KiB by default) is `Internal` (`exchange.cee:1321-1330`).

The reverse proxy meets the same limit: it relays an upstream's fields with `exchange.header`
(`packages/web_proxy/src/proxy.cee:716`, `:813`), so an upstream answer with more than 4 KiB of fields (a Laravel app
behind it, for one) fails, though the client parsed up to `maxHeadBytes` (16 KiB) of it.

### 1.3 What the design records

- Web ADR 0003 amendment 2 (§8): the fields live "in an `OwnedBuffer` allocated once per connection"; nothing is
  allocated per response. It gives no size; 4,096 was chosen in M2's code.
- Web ADR 0001 §3.1: buffers do not grow implicitly; code that needs more than a limit reports it.
- Web ADR 0015 (the idle-connection measurements, 2026-11-18): the response head is one of the 4 KiB blocks of an idle
  HTTP/1.1 connection (40 KiB after "lazy and small buffers", from 68 KiB). The head buffer for requests starts at 4 KiB
  and is `reserve`d up to `maxHeadBytes` only for a longer head, with `OwnedBuffer.reserve` as the explicit
  reallocation; a connection keeps what it reserved. That is the precedent this ADR follows.
- Request heads are already configurable (`Limits.maxHeadBytes`, 16 KiB, 431 past it); response heads are not.

## 2. Decision

1. **A limit.** `web_http`'s `Limits` gains `maxResponseFieldBytes: usize`: the most bytes of a response's fields,
   counted as `ResponseHead` holds them ("name: value\r\n" each; not the status line, `date` or the framing fields the
   writer adds). Default **16,384**, the same as `maxHeadBytes` for requests, so a proxy can relay any head its client
   accepted.
2. **A head that grows.** `ResponseHead` keeps one buffer and gains a limit:
   - `ResponseHead.growing(first: usize, limit: usize)` makes a head of `first` bytes that may grow to `limit`.
     `create(capacity)` stays, as a head that cannot grow (`first == limit`), so code that makes its own heads is
     unchanged.
   - `add` (and `upgradeTo`), when the field does not fit the spare bytes, `reserve`s the buffer to
     `min(limit, max(2 × capacity, needed))`: one explicit reallocation (Web ADR 0001 §3.1), a few at most from 4 KiB to
     16 KiB. Past `limit` it is `FieldError.TooLarge`, as now. A failed reservation leaves the head as it was (no part
     of a field) and is `FieldError.OutOfMemory`, a new variant (§6, question 3).
   - `capacity()`, and `room()` (what `add` can still take before the limit, less the 4 bytes of ": " and CRLF), are
     new, so an application (the Laravel port's cookie jar) can tell before it adds a field whether it fits, and the
     drivers count a kit's real size.
   - `reset()` keeps the capacity: a connection keeps what it reserved, as its request head buffer does (Web ADR 0015).
3. **The drivers** make every head with `ResponseHead.growing(4096, limits.maxResponseFieldBytes)`: the five sites of
   §1.2. `kitBytes` in `web_http1`'s `isolated.cee` and `web_http2`'s `serve.cee` count `response.capacity()` in place
   of `RESPONSE_HEAD_BYTES`, so a crashed request's or stream's grown head is counted (Web ADR 0025). Kits are kept
   with the head they grew (§6, question 2).
4. **HTTP/1.1's `out`.** When the head does not fit `out` even after `out` is flushed (`exchange.cee:1325`), `sendHead`
   `reserve`s `out` to the head's encoded size, one explicit reallocation kept for the connection, rather than answering
   `Internal`. A head is then never refused for `out`'s size, only for `maxResponseFieldBytes` (§6, question 4).
5. **`Exchange.header`** is unchanged: a field past the limit, or one that could not be given room, is still
   `HandlerError.Internal`, before the head is sent.

## 3. Alternatives

- **A. A larger fixed head (16 KiB for every connection).** Simplest, but every HTTP/1.1 connection pays 12 KiB more
  (idle 40 KiB to 52 KiB, undoing a third of Web ADR 0015's saving), and each HTTP/2 stream kit 12 KiB more. Most
  responses (`/small`, static files, JSON APIs without cookies) never need it. Rejected.
- **B. A configurable fixed size** (`Limits.responseHeadBytes`, allocated whole). Keeps 4 KiB by default, but an
  application with cookie sessions must set 16 KiB, and then pays it on every connection and kit, including those that
  never set a cookie (assets, health checks). Simpler than C (no growth path to test); a reasonable fallback if the
  owner prefers no growth.
- **C. Start small, grow on need, up to a limit** (chosen). Idle and ordinary connections cost what they do today;
  only a connection that sends a large head pays, once.
- **D. Grow without a limit** (Hyper, Go's `net/http`, Kestrel do not bound a response's fields). An application bug
  (a field added in a loop) or a proxied upstream could make a connection hold any amount. Rejected; a high limit is
  available to whoever wants one.
- **E. Fields as separate allocations** (a vector of owned fields). An allocation per field and per response, contrary
  to Web ADR 0003 amendment 2; `has` and `fieldBytes` would change. Rejected.
- **F. Send HTTP/1.1's fields uncopied** (a vectored send of the status line, the head's buffer and the framing fields,
  as Web ADR 0030 does for bodies) instead of §2.4's reserve. Saves a copy of the head, but changes the head's path
  for every response to fix a rare case. Could follow as an optimisation.

## 4. Consequences

- **Memory per connection.** Unchanged until a response's fields pass 4 KiB.
  - HTTP/1.1: at most 12 KiB more for the connection's life (its head grown to 16 KiB), plus up to about 1 KiB of
    `out` if a head of nearly the limit is sent (§2.4). An idle connection that never sent a large head: 40 KiB, as
    measured in Web ADR 0015. Isolated requests (Web ADR 0017): each kit's head as well as the connection's.
  - HTTP/2: a stream kit is about 20.5 KiB (`carry`, `out`, `pending` 16 KiB, head 4 KiB, box); with a grown head
    about 32.5 KiB. In flight, at most `maxConcurrentStreams` (100) kits; kept, at most 16, so up to 192 KiB more per
    connection when every kept kit grew (§6, question 2).
  - HTTP/3: a stream's head is made per stream and freed with it; growth costs a reallocation on that stream only.
- **Limits.** A response's fields up to 16 KiB by default, the same as what the server accepts in a request head and
  what the client (and so the proxy) accepts from an upstream. Browsers accept far more (Chrome about 256 KiB of
  response head); but a front proxy may not: nginx's `proxy_buffer_size` (4 or 8 KiB by default) answers 502 for an
  upstream head larger than it, so a Laravel deployment with cookie sessions behind nginx raises it, as PHP's Laravel
  behind nginx raises `fastcgi_buffer_size`. That is to be said in the Laravel port's docs, not enforced here.
- **Attacks.** A response's fields are the application's, not the peer's, so a peer grows them only through what the
  application reflects (a request field echoed, a proxied upstream). The worst it can do is make each connection keep
  a head at the limit: at most `maxResponseFieldBytes` less 4 KiB per connection (per kept kit on HTTP/2), with the
  connection count bounded by admission (the worker count). Header injection is unchanged: `add` still refuses CR, LF,
  NUL and other control bytes, and the framing fields. HPACK: the dynamic table stays at 4 KiB whatever a field's size (a
  field larger than the table is not kept in it, RFC 7541 §4.4); a large block is sent in CONTINUATIONs.
- **The peer's own limits.** `web_http2` stores the peer's SETTINGS_MAX_HEADER_LIST_SIZE (`connection.cee:854`) but
  does not check what it sends against it; RFC 9113 §6.5.2 makes it advisory. Larger heads make that gap more likely
  to be met. Out of scope here; recorded for a later change (answer 500 on the stream, or reset it, when the head is
  over the peer's limit). HTTP/3's SETTINGS_MAX_FIELD_SECTION_SIZE is nghttp3's; the implementation checks how it is
  applied.
- **API.** `Limits` gains a public field: code that builds `Limits { … }` whole, rather than from `Limits.defaults()`,
  must name it. `ResponseHead` gains `growing`, `capacity` and `room`; `FieldError` may gain `OutOfMemory` (a `match`
  without `_` must add the arm). `docs/api/web_http.md` is rewritten (`tools/api_check.py --write`). Pre-1.0, before the
  freeze at v1.0.0-rc.1 (Web ADR 0015 §7.3).
- **Downstream.** The Laravel port can drop its "a cookie that doesn't fit is reported and not sent" for the default
  limit, and keep the check (with `room()`) for a cookie past 16 KiB of fields. httpserver needs no change; it gets the
  default.

## 5. Tests

**Proposed** (none run yet; to be run and recorded with dates when implemented):

- `web_http` (unit): a `growing(4096, 16384)` head takes fields to exactly 16,384 bytes, with `fieldBytes` the same
  bytes as a fixed head of 16,384 given the same fields; one byte more is `TooLarge` and leaves the head unchanged;
  `create(n)` never grows; `room()` agrees with what `add` accepts at each size; `reset()` keeps the capacity; under the
  allocation sweep, a failed reservation is `OutOfMemory` with the head unchanged.
- `web_http1`: a handler sets three `set-cookie` fields of 4,096, 400 and 300 bytes; the response is parsed whole by
  oracles outside the code (Python's h11, which `docs/toolchain.md` lists, and curl in `tests/interop/http1.py`); the
  same pipelined behind a small response; the same with `isolateRequests` (the kit's head and the connection's); a
  head of nearly 16 KiB with `writeBufferBytes` at 16 KiB is sent (§2.4); 16,385 bytes of fields is a 500 before the head.
- `web_http2`: the same response over h2c, decoded by Python's `h2`/`hpack`; a head of 16 KiB of incompressible values
  is sent as HEADERS and CONTINUATION frames; `kitBytes` counts a grown head (a stream that traps after growing it).
- `web_http3`: the same response through ngtcp2's HTTP/3 client (`examples/h3`).
- `web_proxy`: an upstream answer with 9 KiB of fields is relayed whole.
- Memory: Web ADR 0015's idle-connection measurement (`heap`, `run.py`) unchanged for `/small` (40 KiB HTTP/1.1);
  allocations per request unchanged on the 12 h1 and h2c routes of `benchmarks/http`; one more allocation on a route
  that sets a 5 KiB cookie, on its connection's first such response only.
- Sweeps: `python3 tools/run_tests.py --sanitize --alloc-sweep --cancel-sweep` for `web_http`, `web_http1`,
  `web_http2`.
- The Laravel port's cookie-session test with a 4,096-byte cookie, against this branch.

## 6. Questions for the owner

1. **Grow on need (§2, alternative C), or a configurable fixed size (alternative B)?** Recommended: grow on need. Idle
   and ordinary connections keep Web ADR 0015's 40 KiB; only a connection that sends a large head pays, once.
2. **Does an HTTP/2 kit keep a grown head when it is kept for the next stream?** Recommended: yes. An application that
   sends one large head usually sends many (a cookie session sets its cookie on every response), and shrinking would
   cost a reallocation per stream; the worst case is bounded (16 kept kits, 192 KiB more per connection at the default).
3. **A new `FieldError.OutOfMemory`, or a failed reservation reported as `TooLarge`?** Recommended: the new variant.
   The two need different answers (a smaller field, or nothing to do but fail), the API is not frozen yet, and
   `Exchange.header` maps both to `Internal` either way.
4. **HTTP/1.1's `out` reserved for a head larger than it (§2.4), or the limit kept below `writeBufferBytes`?**
   Recommended: reserve. Otherwise a 16 KiB default cannot be sent with the default 16 KiB write buffer, and the two
   limits would have to be set together.
5. **The default limit: 16 KiB?** Recommended: yes, the same as `maxHeadBytes` for requests and the client's limit
   for an upstream's head, so the proxy relays what it parsed. 8 KiB would fit one 4 KiB cookie session with its
   companions but not two large cookies; more than 16 KiB passes what common front proxies accept.

## 7. Answers (the owner, 2026-12-17)

| Question | Answer |
|---|---|
| 1. Grow on need, or a configurable fixed size? | grow on need |
| 2. An HTTP/2 kit keeps a grown head? | yes |
| 3. `FieldError.OutOfMemory`? | yes, a new variant |
| 4. HTTP/1.1's `out` reserved for a larger head? | yes |
| 5. 16 KiB by default? | yes |

## 8. Implementation and runs (2026-12-17)

Implemented as §2 decided, on branch `claude/laravel-gaps`:

- `web_http`: `Limits.maxResponseFieldBytes` (16,384); `ResponseHead.growing`, `capacity`, `limit`, `room`;
  `FieldError.OutOfMemory`; `add` and `upgradeTo` reserve through one private `makeRoom` (twice the capacity, or what
  the field needs, never past the limit). `Exchange.sendHead` reserves `out` to the fields plus 256 bytes
  (`HEAD_EXTRA_BYTES`) when the head does not fit it empty. `respondError` resets the head, so it needs no reserve.
- Drivers: the five sites of §1.2 use `growing(4096, limits.maxResponseFieldBytes)`; `kitBytes` in `web_http1` and
  `web_http2` counts `response.capacity()`. Kept kits keep their grown head (question 2).
- `docs/api/web_http.md` rewritten (`tools/api_check.py --write`). `examples/server` gains `GET /cookies`.

**Tests added:** `web_http`'s `response_head_grows_to_its_limit`, `response_head_room_is_what_add_takes`,
`response_head_create_does_not_grow`, `response_head_grows_by_doubling`; `web_http1`'s `tests/large_heads.cee`
(`three_cookies_past_4_kib_are_sent_whole`, plain, at read sizes 4096, 1000 and 1, pipelined, and isolated;
`fields_at_the_limit_are_sent_past_the_write_buffer`, plain and isolated; `fields_past_the_limit_are_a_500`, and
`/cookies` with a 4 KiB limit); `web_http2`'s `a_head_of_16_kib_is_sent_with_a_continuation` (HEADERS and
CONTINUATION, 16 fields, 16,384 bytes, a 17th field a 500 on its stream); `web_proxy`'s
`an_upstream_head_past_4_kib_is_relayed`; `tests/interop/server.py`'s `/cookies` checks. With the default limit set
back to 4,096, the `web_http1`, `web_http2` and `web_proxy` tests above fail, as they should.

**Runs** (2026-12-17, Linux x86_64, 4 shared cores, released ceesafec 0.95.102, clang, `--cflag -O0`):

| Command | Result |
|---|---|
| `ceesafec test` (native) in `web_http`, `web_http1`, `web_http2`, `web_proxy`, `web_server`, `web_static` | 29, 47, 74, 32, 29, 17 passed; 0 failed |
| `ceesafec test --interp` in `web_http` | 29 passed |
| `ceesafec test --interp` in `web_http1`, `web_http2` | 45 of 47 and 71 of 74 passed; the others timed out at 60 s under a load average of 12 to 16 from other jobs (`streamed_writes_are_gathered`, `shared_pieces_go_in_one_send`, `a_streamed_body_is_gathered_whole_and_in_order`, `id_map_matches_hash_map` among them), none of them a test of this change; all pass natively |
| `--sweep alloc` on the new tests (`web_http` `response_head*`, `web_http1` `cookies` and `fields_`, `web_http2` `16_kib`) | 89, 180, 330, 162 sweep runs; 0 failures |
| `--sweep cancel` on `web_http1`'s `cookies` | 73 sweep runs; 0 failures |
| `python3 tests/interop/server.py` against `examples/server` | 14 checks ok: the three cookies (4,096, 400, 300 bytes) read whole by http.client, h11 0.16.0, h2 4.4.1 over h2c, and curl 8.5.0 with `--http1.1` and `--http2-prior-knowledge` |
| `check_layers.py`, `api_check.py`, `fmt --check`, `doc --missing` | clean |

**Not run here:** `web_http3`'s tests and the HTTP/3 interop (this machine's OpenSSL is 3.0.13; `web_quic` needs 3.5);
the full `run_tests.py` sweeps of every package; Web ADR 0015's idle-memory measurement (`heap`, `run.py`) and the
benchmark's allocations per request (an idle connection allocates the same 4,096-byte head as before, by
construction). Left to CI and the benchmark machine.
