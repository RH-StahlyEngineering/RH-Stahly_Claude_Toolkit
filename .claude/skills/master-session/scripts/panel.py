"""The master session's panel: one page that shows the state file, served on this PC only.

    python -X utf8 -I panel.py [--state FILE] [--port 8791]

Open the printed address in the app's Browser pane or any browser. The server reads the
state file on every request and never writes it; the page keeps nothing and asks again on a
timer. Its one write: POST /answer appends RH's answer on a red row to the inbox next to the
state file (state.py inbox), then tries to wake the master (see `wake`). Stop it with Ctrl+C.
"""
import argparse
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `-I` leaves the script folder out
import state as store  # noqa: E402

HOST = "127.0.0.1"
ANSWER_MAX = 8192  # bytes of one answer's JSON body
DRAIN_MAX = 1 << 20  # a larger body is not read at all: the connection closes after the refusal
WAKE_ENV = "MASTER_PANEL_WAKE"  # JSON argv of a sender; it gets the owner's session ID and the message appended
WAKE_TIMEOUT = 10  # seconds
PAGE = Path(__file__).resolve().parent.parent / "panel" / "index.html"


class Handler(BaseHTTPRequestHandler):
    server_version = "MasterSessionPanel"

    def _send(self, status, content_type, body, head=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _this_pc(self):
        # Only a page opened at this PC's own address may read or answer: a site elsewhere that
        # points its name at 127.0.0.1 sends its own name as Host.
        return (self.headers.get("Host") or "").rsplit(":", 1)[0] in (HOST, "localhost")

    def do_GET(self, head=False):
        if not self._this_pc():
            return self._send(403, "text/plain; charset=utf-8", b"this PC only\n", head)
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", PAGE.read_bytes(), head)
        elif path == "/state.json":
            reply = read_state(self.server.state_path)
            if reply["ok"]:
                reply["inbox"] = store.inbox(self.server.state_path)
            body = json.dumps(reply, ensure_ascii=False).encode("utf-8")
            self._send(200, "application/json; charset=utf-8", body, head)
        else:
            self._send(404, "text/plain; charset=utf-8", b"not found\n", head)

    def do_HEAD(self):
        self.do_GET(head=True)

    def _refuse(self):
        body = b"read-only\n"
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_PUT = do_DELETE = do_PATCH = _refuse

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/answer":
            return self._refuse()
        try:
            size = int(self.headers.get("Content-Length") or "")
        except ValueError:
            size = -1
        # Read the body before any refusal: closing on unread bytes resets the connection, and the page
        # would see no answer instead of the reason.
        raw = self.rfile.read(size) if 0 < size <= DRAIN_MAX else b""
        if size > DRAIN_MAX:
            self.close_connection = True
        status, text = self._answer(size, raw)
        body = (json.dumps(text, ensure_ascii=False) if isinstance(text, dict) else text + "\n").encode("utf-8")
        kind = "application/json" if isinstance(text, dict) else "text/plain"
        self._send(status, kind + "; charset=utf-8", body)

    def _answer(self, size, raw):
        """(status, entry or why not) for one answer. Only the page this server served may send: a page
        elsewhere gets its own Host or Origin refused, and must send JSON, which a plain form can't."""
        if not self._this_pc():
            return 403, "this PC only"
        if self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
            return 403, "only the panel's own page may answer"
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            return 415, "JSON only"
        if size < 0:
            return 411, "length needed"
        if size == 0:
            return 400, "an empty answer"
        if size > ANSWER_MAX:
            return 413, f"an answer is at most {ANSWER_MAX} bytes"
        try:
            sent = json.loads(raw.decode("utf-8"))
            session, kind, text = str(sent["session"]), sent["kind"], str(sent.get("text") or "").strip()
        except (ValueError, KeyError, TypeError, AttributeError):
            return 400, "send {session, kind, text}"
        reply = read_state(self.server.state_path)
        if not reply["ok"]:
            return 409, reply["message"]
        row = next((t for t in store.table(reply["state"]) if t["id"] == session), None)
        if not row or row["colour"] != "red":
            return 409, "that session is not waiting on RH"
        if kind == "accept":
            text = row.get("recommendation") or ""  # the store's pick, not what the page says it is
        elif kind != "text":
            return 400, "kind is accept or text"
        if not text:
            return 400, "nothing to send"
        entry = store.inbox_append(self.server.state_path, session, kind, text, since=row.get("since"))
        entry["woken"] = wake(reply["state"].get("owner"), f"An answer for {session} waits in the panel inbox "
                                                           "(state.py inbox list).")
        return 200, entry

    def log_message(self, *args):  # quiet: the page asks every few seconds
        pass


def wake(owner, message):
    """True when a sender told the master session `owner` that an answer waits. No supported way exists for a
    local script to message a running Claude desktop session (ticket 05), so by default there is no sender
    and the master finds the answer on its own inbox check every few minutes. A sender, when one exists,
    is set as a JSON argv in MASTER_PANEL_WAKE; it must exit 0 once the message is delivered."""
    try:
        argv = json.loads(os.environ.get(WAKE_ENV) or "null")
        if not owner or not isinstance(argv, list) or not argv:
            return False
        done = subprocess.run([*map(str, argv), str(owner), message], capture_output=True, timeout=WAKE_TIMEOUT)
        return done.returncode == 0
    except (ValueError, OSError, subprocess.SubprocessError):
        return False


def read_state(path):
    """What the page shows: the state as the store reads it with the store's own counts, or why it can't be read."""
    try:
        state = store.load(path)
        return {"ok": True, "path": str(path), "state": state, "room": store.room(state)}
    except (OSError, ValueError, KeyError, TypeError) as err:
        return {"ok": False, "path": str(path),
                "message": f"State file {path} is missing or damaged ({err}). "
                           "The master creates it with `python -X utf8 -I scripts/state.py init`."}


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows, reuse would let a second panel share the port


def make_server(state_path, port):
    server = Server((HOST, port), Handler)
    server.state_path = Path(state_path) if state_path else store.default_state_path()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state", help="state file (default: the state store's)")
    parser.add_argument("--port", type=int, default=8791, help="port on 127.0.0.1 (0: any free port)")
    args = parser.parse_args(argv)
    try:
        server = make_server(args.state, args.port)
    except OSError as err:
        print(f"panel: port {args.port} on {HOST} can't be used ({err}). A panel may already be running "
              "there: open it, or pass --port.", file=sys.stderr)
        return 1
    print(f"Panel: http://{HOST}:{server.server_address[1]}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
