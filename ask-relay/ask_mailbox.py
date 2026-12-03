#!/usr/bin/env python3
"""avatar-ask mailbox: the avatar's questions wait here until Muse answers.

The answerer is always the owner's own Muse. This server never answers by
itself and never calls any AI, API or model; it is only a postbox.

HTTP (used by the avatar app):
  POST /ask {"q": "...", "src": "..."} -> {"id": "..."}   (filed in box/q/<id>.json)
  GET  /answer/<id> -> {"status": "pending"}
                     | {"status": "done", "a": "..."}     (when box/a/<id>.txt exists)

Command line (used by Muse, on the machine that holds the box):
  python3 ask_mailbox.py                  run the mailbox server
  python3 ask_mailbox.py --pending        print unanswered questions (one JSON per line)
  python3 ask_mailbox.py --watch          keep printing new unanswered questions as they arrive
  python3 ask_mailbox.py --answer ID TEXT write Muse's reply (TEXT "-" = read from stdin)

Environment (all optional):
  ASK_HOST  address to listen on (default 127.0.0.1). To serve other devices,
            use a PRIVATE-network address of this machine (e.g. its Tailscale
            address). Never a public address: anyone who reaches it can file
            questions.
  ASK_PORT  port (default 8931)
  ASK_BOX   folder of the box (default: ./box next to this file)

Standard library only.
"""
import json
import os
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("ASK_HOST", "127.0.0.1")
PORT = int(os.environ.get("ASK_PORT", "8931"))
BASE = os.environ.get("ASK_BOX") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "box")

Q_MAX = 500     # characters of a question that are kept
A_MAX = 1200    # characters of an answer that are returned


def dirs(base=None):
    base = base or BASE
    q, a = os.path.join(base, "q"), os.path.join(base, "a")
    os.makedirs(q, exist_ok=True)
    os.makedirs(a, exist_ok=True)
    return q, a


def valid_id(qid):
    return bool(qid) and len(qid) <= 32 and all(c in "0123456789abcdef" for c in qid)


def file_question(q, src="", base=None):
    qdir, _ = dirs(base)
    qid = uuid.uuid4().hex[:16]
    rec = {"id": qid, "q": q, "src": src, "at": time.time()}
    tmp = os.path.join(qdir, qid + ".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)
    os.replace(tmp, os.path.join(qdir, qid + ".json"))
    return qid


def lookup(qid, base=None):
    """None (unknown id), {"status": "pending"} or {"status": "done", "a": ...}."""
    if not valid_id(qid):
        return None
    qdir, adir = dirs(base)
    apath = os.path.join(adir, qid + ".txt")
    if os.path.exists(apath):
        with open(apath, encoding="utf-8") as f:
            return {"status": "done", "a": f.read()[:A_MAX]}
    if os.path.exists(os.path.join(qdir, qid + ".json")):
        return {"status": "pending"}
    return None


def pending(base=None):
    """Unanswered questions, oldest first."""
    qdir, adir = dirs(base)
    out = []
    for name in os.listdir(qdir):
        if not name.endswith(".json"):
            continue
        qid = name[:-5]
        if os.path.exists(os.path.join(adir, qid + ".txt")):
            continue
        try:
            with open(os.path.join(qdir, name), encoding="utf-8") as f:
                out.append(json.load(f))
        except (OSError, ValueError):
            continue
    out.sort(key=lambda r: r.get("at", 0))
    return out


def write_answer(qid, text, base=None):
    if not valid_id(qid):
        raise ValueError("bad id")
    qdir, adir = dirs(base)
    if not os.path.exists(os.path.join(qdir, qid + ".json")):
        raise KeyError(qid)
    tmp = os.path.join(adir, qid + ".txt.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text.strip())
    os.replace(tmp, os.path.join(adir, qid + ".txt"))


class Handler(BaseHTTPRequestHandler):
    base = None  # set by make_server

    def log_message(self, fmt, *args):
        sys.stderr.write("ask: %s\n" % (fmt % args))

    def do_POST(self):
        if self.path != "/ask":
            return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(min(n, 16384)) or b"{}")
            q = str(body.get("q", "")).strip()[:Q_MAX]
            src = str(body.get("src", ""))[:40]
        except Exception:
            return self._send(400, {"error": "bad request"})
        if not q:
            return self._send(400, {"error": "empty question"})
        self._send(200, {"id": file_question(q, src, self.base)})

    def do_GET(self):
        if self.path.startswith("/answer/"):
            res = lookup(self.path[len("/answer/"):].strip(), self.base)
            if res is None:
                return self._send(404, {"error": "unknown id"})
            return self._send(200, res)
        return self._send(404, {"error": "not found"})

    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def make_server(host=HOST, port=PORT, base=None):
    dirs(base)
    handler = type("BoundHandler", (Handler,), {"base": base})
    return ThreadingHTTPServer((host, port), handler)


def main(argv):
    if argv[:1] == ["--pending"]:
        for rec in pending():
            print(json.dumps(rec, ensure_ascii=False))
        return 0
    if argv[:1] == ["--watch"]:
        seen = set()
        while True:
            for rec in pending():
                if rec["id"] not in seen:
                    seen.add(rec["id"])
                    print(json.dumps(rec, ensure_ascii=False), flush=True)
            time.sleep(2)
    if argv[:1] == ["--answer"] and len(argv) >= 3:
        text = sys.stdin.read() if argv[2] == "-" else " ".join(argv[2:])
        try:
            write_answer(argv[1], text)
        except (ValueError, KeyError):
            print("unknown id: " + argv[1], file=sys.stderr)
            return 1
        return 0
    if argv:
        print(__doc__)
        return 2
    make_server().serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
