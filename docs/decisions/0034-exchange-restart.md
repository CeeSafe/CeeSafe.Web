# Web ADR 0034 — `Exchange.restart`: an unsent response started again, keeping its fields but its content's

**Status:** accepted 2026-12-17 (the owner: "Accept as proposed"): the five questions of §6 as recommended. Proposed
the same day. Asked for by httpserver's ADR 0001 §2.3.1 (accepted by its owner 2026-12-17, its question 5: "ask
CeeSafe.Web for `Exchange.restart`"), for the Laravel port's gap "an error reply (`exchange.respondError`) starts from
empty headers, so what a handler or middleware set is lost" (`CEESAFE_GAPS.md`, httpserver).
**Scope:** `web_http`'s `Exchange` (`exchange.cee`, one public method) and `ResponseHead` (`response.cee`, one
method to remove fields by name). No change to `respondError`, to the drivers, or to what is sent when no one calls
it.

## 1. Context

A handler or middleware that fails before the head is sent returns `Err(HandlerError.Status(s))` or
`Err(Internal)`; the driver then calls `Exchange.respondError` (`exchange.cee:1564`), which calls
`this.response.reset()` first. Every field set so far is dropped: `Set-Cookie` (Laravel's session cookie),
`Vary`, CORS's and the security headers. The application's `beforeHead` hook does not run either, since
`respondError` encodes the head itself. That is right for the driver's last resort (a trap, an error the application
did not answer), and it is what httpserver ADR 0001 keeps it for.

httpserver wants to answer its own errors through the exchange instead: with the head not sent, drop what the failed
response holds, then send an error page (or an empty reply) with `send`, so the fields that are not about the dropped
content stay and the hook runs. It cannot do that itself:

- It cannot see whether body bytes wait unsent: in `pending` (a response shorter than it gets a `Content-Length`),
  in `gathered` (Web ADR 0026) or in `kept` (Web ADR 0030's shared pieces).
- It cannot remove a field: `ResponseHead` has `add` and `reset` only (`response.cee`), and `Exchange` exposes
  `header` alone.
- `send` after a partial `write` would frame the bytes already buffered with the new body's length.

## 2. Decision

### 2.1 `Exchange.restart`

```ceesafe
/// Starts the response again, if its head has not been sent (Web ADR 0034): drops the body bytes it holds unsent
/// (buffered, gathered or kept), a declared length, its trailers, and its representation fields; the status goes back
/// to 200; the other fields stay, and so does a request to close the connection. True then; false, and nothing
/// changed, once the head was sent (or the response finished, or the exchange switched protocols).
public fn restart(borrow mut this) -> bool
```

- **When it may.** `!sent && !done && !upgraded`. On HTTP/1.1 the head is sent with the first bytes that leave
  (`sendHead`, through `write` past `pending`, `flush`, `send`, `sendFile`), so `restart` is true until then; on
  HTTP/2 and HTTP/3 (`multiplexed`) and for an isolated request (`relayed`, Web ADR 0017) until `streamHead`. A
  caller that gets false does what it does today: return the error, and the driver closes (HTTP/1.1) or resets the
  stream.
- **What goes.** `pending` cleared; `gathered` and `kept` emptied (with `keptLength`); `written` 0, `streaming`
  false, the framing back to its initial value; `responseTrailers` cleared; the declared length (`ResponseHead`'s
  `length`) null; the status 200.
- **Fields dropped** (compared without case): `content-type`, `content-length` (never in the head, the writer's,
  listed for completeness), `content-encoding`, `content-language`, `content-location`, `content-range`, `etag`,
  `last-modified` (RFC 9110 §8, §8.8, §14.4: they describe the representation that is no longer sent), and
  `cache-control` and `expires` (RFC 9111 §5.2, §5.3: a `max-age` meant for the content must not make an error
  cacheable). Every other field stays, in its order: `set-cookie`, `vary`, `www-authenticate`, `retry-after`,
  `location`, CORS's, the security headers, `date` if the handler set one.
- **What stays apart from fields.** `closeConnection()` (a connection decision, not the content's), the request side
  (its body, what was read of it, `100 Continue` not yet sent: the driver's existing rules decide the connection), the
  `keep` verdict.
- **No I/O, no allocation.** It only clears buffers the exchange already has and compacts the head's fields in place,
  so it is a plain `fn`, and cannot fail other than by answering false.

### 2.2 `ResponseHead.removeNamed`

```ceesafe
/// Removes every field whose name is one of `names` (lower case, compared without case), keeping the others in their
/// order, in place. The number removed.
public fn removeNamed(borrow mut this, names: Slice<StringView>) -> usize
```

Public because `Middleware.after` (Web ADR 0007 amendment 1) holds the `ResponseHead`, and a middleware may want to
drop a field another one added; `restart` calls it with §2.1's list.

### 2.3 Unchanged

- `respondError` stays the driver's clean slate: `reset()`, the status, no content.
- `Exchange.header` and `send` are unchanged; after `restart`, the caller adds fields and sends as a handler does.

## 3. Alternatives

- **A. `respondError` keeps the fields** (the gap's literal fix, here alone): fixes the cookies but not the body (no
  page), does not run `beforeHead`, and changes what every driver sends after a trap, where the fields a crashed
  handler left are not clearly meant to go out. Rejected; httpserver ADR 0001 §3 rejects it too.
- **B. `restart` drops every field** (a `reset` the application can call): the application would have to re-add the
  cookies it wants kept, but it does not know which a middleware added. Rejected.
- **C. The caller names the fields to drop** (`restart(drop: Slice<StringView>)`): flexible, but every caller repeats
  the list, and they will disagree on it. With §2.2 public a caller can drop more after `restart`; a fixed list in
  `restart` gives one answer. Question 2.
- **D. An `Exchange.removeHeader(name)` with no restart:** does not reach the unsent body or the declared length.
- **E. Keep `cache-control` and `expires`:** an error page served with the content's `max-age` would be cached by a
  browser or a CDN as the content. Question 3.

## 4. Consequences

- **httpserver** can answer errors through the exchange, keeping `Set-Cookie`, `Vary` and its `after` fields (its ADR
  0001 §2.3); the Laravel port's session cookie reaches a failed middleware's reply. Its manifest pins the release
  that has `restart`.
- **Behaviour without a caller:** none. Nothing in CeeSafe.Web calls `restart`; every driver's answers are the same
  bytes.
- **API:** two public methods; no change to existing signatures. `docs/api/web_http.md` is rewritten
  (`tools/api_check.py --write`). Pre-1.0, before the freeze at v1.0.0-rc.1 (Web ADR 0015 §7.3).
- **Cost:** nothing on a request that does not call it. A call is a pass over the head's fields (at most
  `maxResponseFieldBytes`, Web ADR 0033) and clearing a few buffers.
- **Security:** a field the application set before failing, other than §2.1's list, now goes out on its error reply.
  That is the intent (cookies, `Vary`), but an application that set a field meaning success, then failed, sends it.
  CeeSafe.Web's own handlers (`web_static`, `web_proxy`, `web_server`) do not call `restart`, so it is the caller's
  choice. Header injection is unchanged: no field is added.
- **Size:** about 60 lines in `web_http` (the method, `removeNamed`), about 200 lines of tests.

## 5. Tests

**Proposed** (none run; to be run and recorded with dates when implemented), each with expected bytes written out
from RFC 9112, RFC 9113 and the test applications' routes:

- `web_http` (unit): `removeNamed` removes every occurrence of each name, any case, and keeps the rest in order; a
  name that is a prefix of another (`content` against `content-type`) removes nothing.
- `web_http1`: a handler sets `set-cookie`, `vary`, `content-type`, `etag` and `cache-control`, writes 10 bytes, calls
  `restart`, and sends 404 with "missing": the answer is exactly `HTTP/1.1 404 Not Found`, `set-cookie`, `vary`, the
  hook's `x-hook: 1`, `content-length: 7`, and "missing", with none of the others nor the 10 bytes; the next pipelined
  request is answered. The same with `isolateRequests`. A handler that flushed first: `restart` is false, and the
  output is what it is today. One that wrote `pending`'s capacity, and one that used `writeShared` (kept, Web ADR
  0030) without a flush: `restart` is true and none of those bytes go out. Trailers set before `restart` are not sent.
- `web_http2`: the same route over h2c, decoded with the package's HPACK decoder and Python's `h2`; `restart` after
  the head left is false and the stream is reset as today.
- `web_http3`: the same route through `examples/h3`'s client.
- Sweeps: allocation and cancellation sweeps of `web_http` and `web_http1`.

## 6. Questions for the owner

1. **Add `Exchange.restart` (§2.1), rather than changing `respondError` (§3 A)?** Recommended: yes. It is used only
   where the application chooses to answer, and the driver's last resort stays a clean slate.
2. **A fixed list of dropped fields (§2.1), with `ResponseHead.removeNamed` public for more (§2.2), rather than a list
   from the caller (§3 C)?** Recommended: yes; one answer for every caller, and the list is the one httpserver's owner
   accepted.
3. **Drop `cache-control` and `expires` with the representation fields?** Recommended: yes (§3 E). An application
   that wants an error page cached sets them again after `restart`.
4. **Keep a `closeConnection()` request across `restart`?** Recommended: yes. It says something about the connection
   (a handler that saw a bad client), not the content.
5. **The same on HTTP/2, HTTP/3 and isolated HTTP/1.1 requests?** Recommended: yes; until the head is sent nothing of
   the response has left on any of them, so the rule is the same.

## 7. Answers (the owner, 2026-12-17)

| Question | Answer |
|---|---|
| 1. `Exchange.restart`, rather than changing `respondError`? | yes |
| 2. A fixed list, with `ResponseHead.removeNamed` public? | yes |
| 3. Drop `cache-control` and `expires`? | yes |
| 4. Keep a `closeConnection()` request? | yes |
| 5. The same on HTTP/2, HTTP/3 and isolated HTTP/1.1? | yes |

## 8. Implementation and runs (2026-12-17)

Implemented as §2 decided, on branch `claude/laravel-gaps`, with one addition below the API it names:

- `web_http`: `Exchange.restart` (`!sent && !done && !upgraded`; `dropKept` empties `gathered`, `pending` and `kept`;
  the trailers, `written`, `streaming` and the framing reset; the fields of §2.1, `RESTART_DROPS`, removed; the declared
  length dropped through a package-private `ResponseHead.dropContentLength`; status 200; a `closeConnection()`
  request kept). `ResponseHead.removeNamed(names: Slice<StringView>) -> usize`, public.
- **Addition:** `web_core`'s `OwnedBuffer.removeRange(at, n)`, public: it moves the bytes after a removed field down
  in place, so `removeNamed` allocates nothing (§2.1's "no allocation"). `OwnedBuffer` had no other way to remove
  bytes from the middle of its readable window.
- `docs/api/web_core.md` and `docs/api/web_http.md` rewritten (`tools/api_check.py --write`).

**What the tests found about §2.1's "when it may":** over HTTP/1.1 a first write at least as large as the write buffer
is gathered (Web ADR 0026) when gathering is on, so the head is still unsent and `restart` drops it; an isolated
request's exchange (`relayed`) does not gather, relays such a write at once with its head, and `restart` is then
false. Both are as §2.1 says (true until the head is sent); §5's "one that wrote `pending`'s capacity" is tested as
these two cases.

**Tests added:** `web_core`'s `owned_buffer_remove_range`; `web_http`'s `response_head_remove_named`; `web_http1`'s
`tests/restart.cee`: `restart_drops_the_content_and_keeps_the_cookie` (fields, 10 bytes with a declared length, a
trailer, status 201; then 404 "missing", exact bytes, the next pipelined request answered; plain at read sizes 4096
and 1, and isolated), `restart_drops_a_buffered_body` (16,000 bytes in `pending`), `restart_drops_a_gathered_body`
(20,000 bytes: dropped plain; false and sent when isolated), `restart_drops_a_kept_shared_piece` (`writeShared`, Web
ADR 0030), `restart_after_the_head_is_false` (a flush first: the 201 and its body as today, plain and isolated);
`web_http2`'s `restart_over_http2` (the head decoded: `:status 404`, `set-cookie`, `vary`, `content-length: 7`, no
other field but `date`; body "missing"; a stream that flushed: `restart` false, 201 and its 10 bytes).

**Runs** (2026-12-17, Linux x86_64, 4 shared cores, released ceesafec 0.95.102, clang, `--cflag -O0`):

| Command | Result |
|---|---|
| `ceesafec test` (native) in `web_core`, `web_http`, `web_http1`, `web_http2`, `web_proxy`, `web_server`, `web_static`, `web_sse`, `web_ws`, `web_client` | 30, 30, 52, 75, 32, 29, 17, 7, 26, 24 passed; 0 failed |
| `--sweep alloc` on the new tests: `web_http1` `restart` (5 tests), `web_http2` `restart`, `web_core` `remove_range`, `web_http` `remove_named` | 467, 164, 1, 1 sweep runs; 0 failures (the first run found 17 in the test's own slicing of a short output under a failed allocation, fixed in the test) |
| `--sweep cancel` on `web_http1`'s `restart` tests | 131 sweep runs; 0 failures |
| `check_layers.py`, `api_check.py`, `check`, `fmt --check`, `doc --missing` | clean; `web_http3` checks |

**Not run here:** `web_http3`'s tests and an HTTP/3 `restart` test (this machine's OpenSSL is 3.0.13; `web_quic` needs
3.5): an HTTP/3 stream's exchange takes the same `multiplexed` path as HTTP/2's, but that is not tested. Python's `h2`
was not used for this ADR's HTTP/2 test (the package's own HPACK decoder reads the head); interpreter runs and the
full `run_tests.py` sweeps were not run. Left to CI.
