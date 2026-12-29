"""A tiny website on this computer, for showing a downtime alert.

Start it:  .venv/bin/python demo_site.py
Stop it:   press Ctrl+C. The next uptime check will find it down.

Only this computer can open it. The port must match config.yaml.
"""

import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8050
PAGE = b"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>Demo site</title>
<h1>The demo site is up</h1>
<p>Stop the script with Ctrl+C to take it down.</p>
</html>
"""


class DemoPage(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)


def make_server(port: int = PORT) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), DemoPage)


def main() -> int:
    try:
        server = make_server()
    except OSError as error:
        print(f"Could not start on port {PORT}: {error}", file=sys.stderr)
        return 1
    print(f"Demo site is up at http://localhost:{PORT}  (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDemo site stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
