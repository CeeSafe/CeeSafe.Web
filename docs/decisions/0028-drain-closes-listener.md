# Web ADR 0028 — A drain closes the listener, so new connections are refused at once

**Status:** proposed 2026-12-02, with CeeSafe ADR 0297, for CosmoStore's gap G45 (its ADR-0155 slice 1; the owner: "Go
ahead with the defaults"). Implemented on branch `g45-drain-closes-listener`; needs a ceesafec with CeeSafe ADR 0297
(`AsyncTcpListener.stopAccepting`), not yet released: the release after 0.95.43. Not on main until that release exists
(`docs/toolchain.md`).
**Scope:** `web_transport`: `Incoming.stop` (a default method), `Listener.stopAccepting`, `MockIncoming`'s `stop`, and
both `ConnectionServer.run` and `runIsolated`; tests in `tests/server.cee` and `tests/isolated.cee`.

## 1. Context

- `ConnectionServer.run` and `runIsolated` borrow their `Incoming` for the whole run. When the drain starts, their
  workers stop asking it for connections (Web ADR 0021's `drainBegun`), but a `Listener`'s socket stays open until the
  run returns, up to `limits.graceMs` later.
- Meanwhile the kernel completes new clients' handshakes into the backlog and nobody answers them. A client or a load
  balancer waits out its own timeout rather than being refused and trying another server (CosmoStore's G45: on its
  production host every redeploy drains for up to 20 s).
- lib/std had no way to close an async listener while tasks share it; CeeSafe ADR 0297 adds
  `AsyncTcpListener.stopAccepting()`, through a shared borrow.

## 2. Decision

- **`Incoming` gains `@effects() fn stop(borrow this) {}`**, a default method that does nothing, so every other
  implementation (httpserver's `SharedListener`, say) compiles unchanged and keeps today's behaviour. Best effort: it
  returns nothing, and a source that cannot stop goes on as before.
- **`Listener.stopAccepting() -> Result<void, NetError>`** calls lib/std's; its `Incoming.stop` calls it and ignores
  an error (`Unsupported` on Windows and in the interpreter, where the drain behaves as before).
- **`MockIncoming`'s `stop` closes its queue**, as `close` does.
- **Both `run` and `runIsolated` call `incoming.stop()` the moment `drain.wait()` returns**, before the grace's sleep.
  - Connections already accepted are served as before, through the grace.
  - A connection an `accept` returned in the turn the drain starts is still served (Web ADR 0021): the stop closes
    only what the kernel had not yet handed over. Those it had completed but not handed over are reset.
  - A worker whose `accept` the stop ends gets `Closed`, which it already treats as the source's end.
  - A listener a drain has stopped cannot serve another run: every `accept` on it is `Closed` until it is dropped;
    bind a new one.

## 3. Options weighed

- **Stop from the workers:** each would race to call it; the drain's own task is the one place that runs once.
- **A `close()` the caller makes (G45's suggestion):** the caller holds only a borrow while `run` runs; the drain is
  already `run`'s signal.
- **Drop the listener when the drain starts:** `run` borrows it, and the workers' borrows last as long as a connection
  is served.

## 4. Tests

- `server_drain_refuses_new_connections` (`tests/server.cee`) and `isolated_drain_refuses_new_connections`
  (`tests/isolated.cee`): a client sends a request whose handler takes 500 ms; the drain starts; a new TCP connect is
  refused (`Io(ConnectionRefused)`) within a second; the request in flight is answered; the report counts one accepted,
  one served, none forced; descriptors back to their count. Where listeners cannot stop (`stopsWork()`), the refusal is
  not asserted.
- `openDescriptors` (`tests/support.cee`) binds its probe once before counting: the process's first listener also makes
  the runtime's placeholder for stopped listeners (CeeSafe ADR 0297 §2.2), kept for the process, which otherwise made
  the first count unusable.

## 5. Runs (2026-12-02, macOS arm64, `out/ceesafec` of CeeSafe's `adr/listener-stop`, 0.95.45 by its tree)

- `web_transport`: `ceesafec test`, 49 tests passed natively and interpreted (the refusal not
  asserted there). Without the `incoming.stop()` calls the native `server_drain_refuses_new_connections` fails ("a
  client during the drain is refused within a second").
- `tools/run_tests.py` with the same compiler: 26 runs passed, 0 failed, 2 skipped (web_quic and web_tls in the
  interpreter, which call C); `web_transport` 49 natively and 49 interpreted; `check_layers.py` ok;
  `api_check.py`: `docs/api/web_transport.md` updated by hand for this change only, since main's pages already differ
  from what 0.95.43's `ceesafec doc` writes (it lists impl methods).
- On Linux the same mechanism was run in CeeSafe's own test (CeeSafe ADR 0297 §5), not this package's tests.
- After CeeSafe's review fixes (`25857f01`): `run_tests.py` again 26 runs passed, 0 failed, 2 skipped; `check_layers.py`
  ok.
