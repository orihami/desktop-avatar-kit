#!/usr/bin/env python3
"""avatar-ask: the desktop avatar's question relay.

POST /ask {"q": "..."} -> runs the local Claude (Pro login, headless) with a
short-answer instruction and returns {"a": "..."}. Bound to the tailnet
address only. Standard library only.
"""
import json
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import os

# Bind to the relay machine's private-network address (e.g. its Tailscale IP).
# Never expose this port publicly: anyone who can reach it can ask questions.
HOST = os.environ.get("ASK_HOST", "127.0.0.1")
PORT = int(os.environ.get("ASK_PORT", "8931"))
CLAUDE = os.environ.get("ASK_CLAUDE", "claude")
TIMEOUT = 100

PROMPT = """あなたはデスクトップに常駐する小さなキャラクターの「頭脳」として、持ち主からの短い質問に答えます。
ルール: 日本語で答える。吹き出しに表示するので、原則3行以内・120字以内で簡潔に。箇条書きは最小限。分からないことは分からないと言う。

質問: {q}
"""


class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("ask: %s\n" % (fmt % args))

    def do_POST(self):
        if self.path != "/ask":
            return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(n) or b"{}")
            q = str(body.get("q", "")).strip()[:500]
        except Exception:
            return self._send(400, {"error": "bad request"})
        if not q:
            return self._send(400, {"error": "empty question"})
        try:
            p = subprocess.run([CLAUDE, "-p", PROMPT.format(q=q)],
                               stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, timeout=TIMEOUT)
            a = (p.stdout or "").strip()
            if not a:
                a = "（答えが返ってこなかった）"
        except subprocess.TimeoutExpired:
            a = "（時間切れ。もう一度聞いて）"
        except Exception as ex:
            a = f"（裏側でエラー: {ex.__class__.__name__}）"
        self._send(200, {"a": a[:600]})

    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
