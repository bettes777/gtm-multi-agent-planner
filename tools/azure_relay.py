"""Local relay: OpenAI-style API on localhost -> Azure OpenAI (API Management gateway).

Why: n8n's Azure OpenAI node builds its URL from "Resource Name" and could not
reach the shared gateway. n8n's plain OpenAI Chat Model node can use a custom
Base URL, so it talks to this relay, which forwards each request in the Azure
format that works with curl.

Run (endpoint and key are read from the environment, never stored in a file):
    export AZURE_ENDPOINT=https://<your-gateway>.azure-api.net
    read -s -p "Paste API key: " AZURE_API_KEY; echo; export AZURE_API_KEY
    python3 azure_relay.py
n8n OpenAI credential: Base URL http://127.0.0.1:8010/v1 (not "localhost": Node.js may try IPv6 ::1 first), API Key: any text.
"""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GATEWAY = os.environ.get("AZURE_ENDPOINT", "").rstrip("/")  # e.g. https://<your-gateway>.azure-api.net
API_VERSION = os.environ.get("AZURE_API_VERSION", "2024-12-01-preview")
DEPLOYMENT = os.environ.get("AZURE_DEPLOYMENT", "gpt-5-mini")
PORT = int(os.environ.get("RELAY_PORT", "8010"))
KEY = os.environ.get("AZURE_API_KEY", "")
MIN_GAP_S = float(os.environ.get("RELAY_MIN_GAP_S", "2"))      # pause between requests to stay under rate limits
MAX_429_RETRIES = int(os.environ.get("RELAY_429_RETRIES", "6"))  # waits ~5,10,20,40,60,60s (or Retry-After)
_gate = threading.Lock()
_last = [0.0]


def _throttle():
    with _gate:
        wait = MIN_GAP_S - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()


class Relay(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # body ends when the connection closes (works for streaming)

    def _send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # n8n lists models when testing the credential / filling the Model dropdown
        if self.path.rstrip("/").endswith("/models"):
            return self._send_json(200, {"object": "list", "data": [
                {"id": DEPLOYMENT, "object": "model", "created": 0, "owned_by": "azure"}]})
        self._send_json(404, {"error": {"message": f"relay: unsupported GET {self.path}"}})

    def do_POST(self):
        # /v1/chat/completions -> /openai/deployments/<deployment>/chat/completions?api-version=...
        sub = self.path.split("?")[0]
        sub = sub[len("/v1"):] if sub.startswith("/v1") else sub
        if sub != "/chat/completions":
            return self._send_json(404, {"error": {"message": f"relay supports /v1/chat/completions only, got {self.path}. "
                                                              "In n8n, turn off 'Use Responses API' if shown."}})
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        url = f"{GATEWAY}/openai/deployments/{DEPLOYMENT}{sub}?api-version={API_VERSION}"
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"api-key": KEY, "Content-Type": "application/json"})
        for attempt in range(MAX_429_RETRIES + 1):
            _throttle()
            try:
                resp = urllib.request.urlopen(req, timeout=300)
                break
            except urllib.error.HTTPError as e:
                err = e.read()
                if e.code == 429 and attempt < MAX_429_RETRIES:
                    ra = e.headers.get("Retry-After") or e.headers.get("retry-after")
                    delay = float(ra) if ra and ra.replace(".", "", 1).isdigit() else min(5 * 2 ** attempt, 60)
                    print(f"relay: 429 rate limited ({err[:150]!r}); waiting {delay:.0f}s, retry {attempt + 1}/{MAX_429_RETRIES}", flush=True)
                    time.sleep(delay)
                    continue
                print(f"relay: POST {self.path} -> {e.code} {err[:300]!r}", flush=True)
                self.send_response(e.code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(err)
                return
            except Exception as e:  # noqa: BLE001
                print(f"relay: POST {self.path} -> error {e}", flush=True)
                return self._send_json(502, {"error": {"message": f"relay could not reach gateway: {e}"}})
        with resp:
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
            self.end_headers()
            while chunk := resp.read(4096):  # stream through (SSE or plain JSON)
                self.wfile.write(chunk)
                self.wfile.flush()
        print(f"relay: POST {self.path} -> {resp.status}", flush=True)

    def log_message(self, *args):  # keep the terminal quiet; we print our own lines
        pass


if __name__ == "__main__":
    if not GATEWAY:
        sys.exit("AZURE_ENDPOINT is not set, e.g.  export AZURE_ENDPOINT=https://<your-gateway>.azure-api.net")
    if not KEY:
        sys.exit("AZURE_API_KEY is not set. Run:  read -s -p 'Paste API key: ' AZURE_API_KEY; echo; export AZURE_API_KEY")
    print(f"relay: http://127.0.0.1:{PORT}/v1  ->  {GATEWAY} (deployment {DEPLOYMENT}, api-version {API_VERSION}, "
          f"min gap {MIN_GAP_S}s, 429 retries {MAX_429_RETRIES})", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Relay).serve_forever()
