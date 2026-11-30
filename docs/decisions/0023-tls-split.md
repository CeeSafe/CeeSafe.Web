# Web ADR 0023 — A TLS connection read and written at once: TlsTransport.split

**Status:** accepted 2026-11-30 (the owner chose it to make Cee Support's relay forward both ways at once: "Split in
web_tls"). Implemented (§4).
**Scope:** `web_tls` (`TlsTransport.split`, `TlsSplit`, the shim's context in an owner of its own: `WtConn`),
`web_transport` (`PlainStream.intoTcp`, `TcpTransport.intoStream`). No change to a type's existing behaviour.

## 1. Context

A `TlsTransport` takes `borrow mut` for every read and write (Web ADR 0002 §3.2), so one task uses it at a time. A
relay forwarding a connection to another, both ways, does it in one task: it races the two reads, then writes what
came to the other side. While it waits to write one way it reads neither: when one side stops reading for a while,
the other direction stops too. Cee Support's relay (`rq.iserveus.com`) did that, and a large paste through it held up
its frames; a session reading frames while it writes a file would want the same.

lib/std's `AsyncTcpStream` takes shared borrows for `read` and `write` (CeeSafe's ADR 0035), so two tasks of one
thread may read and write one socket at once; what stood between that and TLS was the transport.

## 2. Decision

`TlsTransport.split(this) -> Result<TlsSplit, NetError>` gives the connection, after its handshake, as a `TlsSplit`
whose `read(borrow this, …)` and `write(borrow this, …)` may run at once in two tasks of one thread (`Async.scope`'s
`spawn`; `TlsSplit` is not thread-safe):

- **The shim's context is shared through a `RefCell`**, borrowed only between awaits, never across one, so the two
  tasks' calls into OpenSSL never overlap. The socket is the `AsyncTcpStream` itself (`PlainStream.intoTcp`,
  `TcpTransport.intoStream`), read and written through shared borrows.
- **Writes take turns** through an `AsyncMutex`: the writer's records and a reply the reader owes (a key update) are
  taken from the shim and written in the shim's order, by one task at a time. The reader flushes an owed reply only
  when no flush is under way: one under way takes it, and waiting for the turn would put the reader behind a writer
  that the peer is not reading while the peer's reader waits behind its own writer, so both stop (found by §4's test).
- **Reads may be cancelled** and lose nothing: ciphertext read and not yet fed stays in the shared engine. A failed
  write poisons the split, and so does a write cancelled partway (seen by the next: its records may have gone in
  part), as for every transport (Web ADR 0001 §3.4).
- **TCP only.** A mock, a poisoned transport or one whose writing was shut is `Err(NetError.Closed)`.
- To move the context out of a transport, it is now owned by `WtConn`, which frees it; `TlsTransport` no longer has a
  `drop` of its own. Nothing else about `TlsTransport` changes.

## 3. Alternatives

- **The relay drives the shim and the socket itself.** It works, and duplicates part of `web_tls` in an application.
- **Cancel-safe writes on `TlsTransport`.** A relay could then race a write against the other side's read; it needs
  `writeSome` all the way down, and still one task, so one direction's write in flight blocks the other's reads.

## 4. Tests

- `packages/web_tls/tests/split.cee` `both_ways_at_once` (2026-11-30): over loopback TLS, each end writes 8 MiB while
  it reads the other's 8 MiB, each end's pattern its own, checked byte for byte. One task per end, writing before it
  reads, stops for good (both sockets' buffers fill); split, it passes in about 4 s. It first hung at 1 MiB (passing
  at 100 KiB): the reader waited for the turn behind its own writer, which §2's rule ends.
- `ceesafec test` in `packages/web_tls` (21 passed) and `packages/web_transport` (47 passed), with ceesafec 0.80.0
  (CI's) and 0.95.31, macOS arm64. `tools/check_layers.py` ok; `tools/api_check.py --write` with 0.80.0.
