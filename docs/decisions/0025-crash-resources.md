# Web ADR 0025 — A crashed connection's socket is closed, and a crashed request's kit counted

**Status:** accepted 2026-12-01, with CeeSafe ADRs 0289 and 0290 (the owner: "Yes, I accept the ADRs as written. Go
ahead"), whose §2.3 and §2.5 each said a Web ADR would record CeeSafe.Web's call. Implemented (§3); needs ceesafec 0.95.41, which released CeeSafe ADRs 0289 and 0290 (`docs/toolchain.md`).
**Scope:** `web_transport`'s `settle` (`server.cee`), `web_http1`'s isolated relay and `web_http2`'s stream tasks
(`Isolation.given` for their kits); `web_transport`'s test `isolated_trap_over_tcp`. No public API change.

## 1. Context

Measured with httpserver's bench on the Xeon (httpserver's `docs/elixir-benchmark.md`, "With ceesafec 0.95.38",
and CeeSafe ADRs 0289 §1, 0290 §1):

- Under isolated connections (Web ADR 0016) every crash leaked its connection's descriptor: `settle` shut the socket
  through its closer (CeeSafe ADR 0175 §2.7) but nothing could close it. At the default limit of 1 024 descriptors a
  worker stopped accepting after about 1 000 crashes; httpserver recycled workers every 100 crashes to stay under it.
- Under isolated requests (Web ADR 0017) a crash leaked about 33 KB and `Isolation.report().leakedBytes` counted none
  of it: the request's kit (Web ADR 0022) is the connection's allocation, moved into the request.

## 2. Decision

1. **`settle` closes a crashed connection's descriptor** after shutting it: `unsafe closer.closeCrashed(crash)`
   (CeeSafe ADR 0289). Its `Safety:` is CeeSafe.Web's own: a connection's stream is given to its isolated task alone
   and never leaves it. The handler serves it in that task; HTTP/2 and HTTP/3 streams reach it through channels; an
   isolated request is a unit inside the connection's, which does not hold the stream.
2. **A kit moved into an isolated task is counted**: right after the spawn, `Isolation.given(task, bytes)` (CeeSafe
   ADR 0290) with the kit's capacities, in `web_http1`'s relay (the request kit: head, carry, out, pending, the
   response head's 4 096 and the held body) and in `web_http2` (the stream kit: carry, out, pending and the response
   head). HTTP/3's stream task makes its buffers itself, under its own budget; the connection task's frame is the
   runtime's to count (ADR 0290 §2.1).

## 3. Implementation and tests

- `packages/web_transport/src/server.cee` (`settle`), `packages/web_http1/src/isolated.cee` (`kitBytes`, the spawn),
  `packages/web_http2/src/serve.cee` (`kitBytes`, the spawn).
- `web_transport`'s `isolated_trap_over_tcp` counted the process's descriptors after two crashed connections and
  expected two more than before, the leak. It now expects none more where closers can be made, and two in the
  interpreter, where `closer()` is `Unsupported` (CeeSafe ADR 0175 §10) and `closeCrashed` is never reached.
- Run (2026-12-01, macOS arm64, with a ceesafec built from CeeSafe's branch of ADRs 0289 and 0290): `web_transport`
  47 passed, `web_http1` 40, `web_http2` 61, `web_server` 29; `isolated_trap_over_tcp` natively and interpreted.
