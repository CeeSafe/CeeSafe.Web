# Web ADR 0032 — HTTP/2's server grants uploads 1 MiB a stream and 2 MiB a connection

**Status:** accepted 2026-12-09 (the owner, moving Marivil's production proxy to cee-proxy so that a 15 MB video
from an iPhone stops taking a minute to send: "Go ahead, tag and deploy the proxy", then "Migrate to ceeproxy").
**Scope:** `web_http2`'s `settings.cee` (`H2Settings.server`) and `serve.cee` (the connection's window at the start).
Amends Web ADR 0011 §3.3's table. No change to the API, to framing, or to the client's settings.

## 1. Context

Web ADR 0011 §3.3 gave each stream HTTP/2's default window, 65,535 bytes, and raised the connection's to 1 MiB. A
request body can then have at most 64 KiB in flight, whatever the connection's window: an upload moves at 64 KiB a
round trip. Marivil's iPhone app sends a 15 MB video through the production proxy at a 180 ms round trip; it took
about a minute. (The production proxy was then CosmoProxy, whose .NET server had the same 65,535 windows; its fix is
CosmoApiServer 4.0.23, measured at 77 s before and 31 s after for 15 MB at 110 ms, the link's own limit.)

## 2. Decision

- `H2Settings.server` announces SETTINGS_INITIAL_WINDOW_SIZE **1 MiB** (1,048,576).
- `serve` raises the connection's window to **2 MiB** (2,097,152) at the start: two streams' worth of upload in flight.
- Credit comes back as before: a stream's once its handler has read half of the window, the connection's once half
  of it is read. A client that opened a stream before it saw the SETTINGS has that stream's window raised by them
  (RFC 9113 §6.9.2), so it never waits on the larger half.

At a 180 ms round trip a stream can now move about 5.8 MB a second, more than a phone's uplink.

## 3. Consequences

- **Memory:** a body is read by its handler as it arrives, and credit is given back only as it is read: what a
  connection can hold unread is its window, 2 MiB instead of 1 MiB, per connection.
- Kestrel's defaults are close (768 KiB a stream, 1 MiB a connection).

## 4. Alternatives

- **Larger windows** (CosmoApiServer's 4 MiB and 16 MiB): that server buffers a body whole anyway, so its windows cost
  nothing more; here they would raise what a slow handler leaves unread per connection.
- **Leaving it to the clients** (uploads over HTTP/1.1): each client would route around the server.

## 5. Tests

`web_http2`'s `the_server_grants_uploads_large_windows`; `flow_control_rfc9113_6_9` announces 65,535 itself, which
its overflow is about.
