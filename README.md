# CeeSafe.Web

A networking and web framework written in [CeeSafe](https://ceesafe.github.io/CeeSafe/): HTTP/1.1, streaming and SSE,
TLS, an HTTP client, WebSockets, HTTP/2, a reverse proxy and HTTP/3. It aims for bounded memory, predictable
backpressure and standards compliance.

**Status:** pre-1.0, usable. Milestones M0–M10 are done (`docs/milestones/`), and the latest release is v0.6.0, the
library packages at 0.6.0 (implementation plan §11, item 23). HTTP/1.1, HTTP/2 (TLS ALPN `h2` and cleartext `h2c`),
HTTP/3 over QUIC, TLS, SSE, WebSockets, the HTTP client, the reverse proxy and static files all serve and pass their
milestones' gates; [httpserver](https://github.com/CeeSafe/httpserver) is built on these packages. Not yet done: v1.0
hardening (Web ADR 0015): the external audit, and the API freeze at v1.0.0-rc.1, so the public API (`docs/api/`) may
still change. Main builds with a released ceesafec only; its minimum is in `docs/toolchain.md` and CI
(`.github/workflows/ci.yml`).

- Plan: [`docs/implementation-plan.md`](docs/implementation-plan.md)
- Decisions: [`docs/decisions/`](docs/decisions/README.md)
- Work needed in CeeSafe itself: [`docs/ceesafe-upstream-work.md`](docs/ceesafe-upstream-work.md)
- Toolchain: [`docs/toolchain.md`](docs/toolchain.md)

## Packages

| Package | Milestone | Contents |
|---|---|---|
| `web_core` | M0 | buffers, `Deadline`, `NetError`, the `Transport` interface, `ConnectionContext` |
| `web_transport` | M0–M1 | TCP and mock transports, the acceptor interfaces, the listener with admission and drain |
| `web_http` | M2 | protocol-neutral HTTP: requests, bodies, responses, handlers, middleware |
| `web_http1` | M2 | the HTTP/1.1 engine and driver |
| `web_sse` | M3 | Server-Sent Events |
| `web_tls` | M4 | TLS over OpenSSL |
| `web_client` | M5 | the HTTP client |
| `web_ws` | M6 | WebSockets |
| `web_http2` | M7 | HTTP/2 and HPACK |
| `web_proxy` | M8 | the reverse proxy |
| `web_static` | M9 | static files: validators, conditionals, one byte range, `sendFile` ([README](packages/web_static/README.md)) |
| `web_quic` | M10 | QUIC over vendored ngtcp2, behind a sans-I/O shim (Web ADR 0014) |
| `web_http3` | M10 | HTTP/3 and QPACK over QUIC; 0-RTT and replay ([README](packages/web_http3/README.md)) |
| `web_server` | M1–M3 | server, router, middleware pipeline |

Allowed dependencies: Web ADR 0004 §3.5, checked by `python3 tools/check_layers.py`.

## Working on it

```sh
python3 tools/check_layers.py
cd packages/web_core && ceesafec fetch && ceesafec check
```

See [`AGENTS.md`](AGENTS.md) for the project's rules.

## License

CeeSafe.Web is licensed under the GNU General Public License, version 2 only ([COPYING](COPYING)), as CeeSafe is,
with an exception that permits linking it with OpenSSL ([COPYING.OPENSSL](COPYING.OPENSSL)), which `web_tls` does.
`web_tls`'s Android builds carry Mozilla's root certificate list (`packages/web_tls/c/roots_mozilla.pem`, curl's
extract of it), which is under the Mozilla Public License 2.0 ([COPYING.MPL](COPYING.MPL)); Web ADR 0018.
