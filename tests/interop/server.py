"""Interop check of examples/server (Web ADR 0007 §3.4) over real TCP with Python's http.client.

Build the example first (cd examples/server && ceesafec build), then:
    python3 tests/interop/server.py [path to the server]
"""
import http.client, pathlib, subprocess, sys, time

exe = sys.argv[1] if len(sys.argv) > 1 else str(pathlib.Path(__file__).resolve().parents[2] / "examples/server/out/server")
port = 18093
proc = subprocess.Popen([exe], env={"CW_PORT": str(port)}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
for _ in range(50):
    try:
        http.client.HTTPConnection("127.0.0.1", port, timeout=2).request("GET", "/stats"); break
    except OSError:
        time.sleep(0.1)

def req(method, path, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, body=body)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, dict((k.lower(), v) for k, v in r.getheaders()), data

checks = []
def check(name, cond, got):
    checks.append(cond)
    print(("ok  " if cond else "FAIL") + f" {name}: {got}")

s, h, b = req("GET", "/")
check("GET /", s == 200 and b == b"hello, world" and h.get("server") == "ceesafe-web" and h.get("content-type") == "text/plain" and "date" in h, (s, h, b))
s, h, b = req("GET", "/hello/w%C3%B6rld")
check("GET /hello/:name", s == 200 and b == "hello, wörld".encode(), (s, b))
s, h, b = req("POST", "/echo", b"ping pong")
check("POST /echo", s == 200 and b == b"ping pong", (s, b))
s, h, b = req("DELETE", "/echo")
check("DELETE /echo", s == 405 and h.get("allow") == "POST, OPTIONS" and h.get("server") == "ceesafe-web", (s, h.get("allow")))
s, h, b = req("GET", "/nope")
check("GET /nope", s == 404, s)
s, h, b = req("HEAD", "/")
check("HEAD /", s == 200 and h.get("content-length") == "12" and b == b"", (s, h.get("content-length")))
# Web ADR 0033: three cookies of 4,096, 400 and 300 bytes of name and value, past the head's first 4 KiB, read by
# four parsers outside the code: http.client, h11, h2 (over h2c by prior knowledge) and curl (both protocols).
import socket
def letters(n):
    return "".join(chr(97 + i % 26) for i in range(n))
want_cookies = ["s=" + letters(4094), "id=" + letters(397), "x=" + letters(298)]
extra = 0

c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
c.request("GET", "/cookies")
r = c.getresponse()
got = r.headers.get_all("set-cookie")
check("GET /cookies (http.client)", r.status == 200 and r.read() == b"ok" and got == want_cookies, (r.status, [len(v) for v in got or []]))
c.close()
extra += 1

try:
    import h11
    conn = h11.Connection(h11.CLIENT, max_incomplete_event_size=65536)
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.sendall(conn.send(h11.Request(method="GET", target="/cookies", headers=[("Host", "x"), ("Connection", "close")])))
    sock.sendall(conn.send(h11.EndOfMessage()))
    resp, body = None, b""
    while True:
        ev = conn.next_event()
        if ev is h11.NEED_DATA:
            conn.receive_data(sock.recv(65536))
        elif isinstance(ev, h11.Response):
            resp = ev
        elif isinstance(ev, h11.Data):
            body += ev.data
        elif isinstance(ev, (h11.EndOfMessage, h11.ConnectionClosed)):
            break
    sock.close()
    got = [v.decode() for k, v in resp.headers if k == b"set-cookie"]
    check("GET /cookies (h11)", resp.status_code == 200 and body == b"ok" and got == want_cookies, (resp.status_code, [len(v) for v in got]))
    extra += 1
except ImportError:
    print("skip h11: not installed")

try:
    import h2.connection, h2.config, h2.events
    conn = h2.connection.H2Connection(config=h2.config.H2Configuration(client_side=True, header_encoding="utf-8"))
    conn.initiate_connection()
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    conn.send_headers(1, [(":method", "GET"), (":path", "/cookies"), (":scheme", "http"), (":authority", "x")], end_stream=True)
    sock.sendall(conn.data_to_send())
    headers, body, done = None, b"", False
    while not done:
        data = sock.recv(65536)
        if not data:
            break
        for ev in conn.receive_data(data):
            if isinstance(ev, h2.events.ResponseReceived):
                headers = ev.headers
            elif isinstance(ev, h2.events.DataReceived):
                body += ev.data
                conn.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
            elif isinstance(ev, h2.events.StreamEnded):
                done = True
        sock.sendall(conn.data_to_send())
    conn.close_connection()
    sock.sendall(conn.data_to_send())
    sock.close()
    got = [v for k, v in headers or [] if k == "set-cookie"]
    status = dict(headers or []).get(":status")
    check("GET /cookies (h2, h2c)", status == "200" and body == b"ok" and got == want_cookies, (status, [len(v) for v in got]))
    extra += 1
except ImportError:
    print("skip h2: not installed")

def curl(*flags):
    out = subprocess.run(["curl", "-s", "-D", "-", "-o", "/dev/null", *flags, f"http://127.0.0.1:{port}/cookies"],
                         capture_output=True, timeout=10).stdout.decode()
    return [line.split(": ", 1)[1] for line in out.split("\r\n") if line.lower().startswith("set-cookie: ")]
for flag in ["--http1.1", "--http2-prior-knowledge"]:
    got = curl(flag)
    check(f"GET /cookies (curl {flag})", got == want_cookies, [len(v) for v in got])
    extra += 1

s, h, b = req("GET", "/stats")
# Requests that reached the middleware: the readiness probe, then the 6 above, the cookies' ones, then this one.
check("GET /stats", s == 200 and b == str(8 + extra).encode(), b)
s, h, b = req("POST", "/stop")
check("POST /stop", s == 200 and b == b"stopping", b)
try:
    out, _ = proc.communicate(timeout=10)
    check("drained and exited 0", proc.returncode == 0 and b"server: drained" in out, (proc.returncode, out))
except subprocess.TimeoutExpired:
    proc.kill()
    check("drained and exited", False, "timeout")
sys.exit(0 if all(checks) else 1)
