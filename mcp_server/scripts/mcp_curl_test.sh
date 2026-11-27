#!/usr/bin/env bash
# Test the research MCP server with plain curl (SSE transport).
#
# How SSE MCP works: you open a long-lived GET /sse stream; the server sends an
# "endpoint" event with a session URL; you POST JSON-RPC messages to that URL
# and the replies arrive on the SSE stream (the POST itself returns 202).
#
# Usage:  bash scripts/mcp_curl_test.sh [base_url]     default http://localhost:8000
set -euo pipefail
BASE="${1:-http://localhost:8000}"
STREAM=$(mktemp)
trap 'kill $CURL_PID 2>/dev/null || true; rm -f "$STREAM"' EXIT

echo "== 1. Health check"
curl -sf "$BASE/health"; echo

echo "== 2. Open SSE stream"
curl -sN "$BASE/sse" > "$STREAM" &
CURL_PID=$!
for _ in $(seq 1 20); do grep -q '^data: ' "$STREAM" && break; sleep 0.25; done
ENDPOINT=$(grep -m1 '^data: ' "$STREAM" | sed 's/^data: //' | tr -d '\r')
echo "session endpoint: $ENDPOINT"

post() { curl -s -o /dev/null -w "POST %{http_code}\n" -X POST "$BASE$ENDPOINT" -H 'Content-Type: application/json' -d "$1"; sleep 0.7; }

echo "== 3. initialize + initialized"
post '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"curl-test","version":"1.0"}}}'
post '{"jsonrpc":"2.0","method":"notifications/initialized"}'

echo "== 4. tools/list"
post '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'

echo "== 5. tools/call classify_source"
post '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"classify_source","arguments":{"url":"https://www.census.gov/construction/c30/c30index.html"}}}'

echo "== 6. tools/call register_evidence"
post '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"register_evidence","arguments":{"run_id":"curl-test","question_id":"Q1","claim":"Test claim from curl","url":"https://www.agc.org/"}}}'

echo "== 7. tools/call list_evidence"
post '{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"list_evidence","arguments":{"run_id":"curl-test"}}}'

echo
echo "== Responses received on the SSE stream:"
grep "^data: {" "$STREAM" | sed "s/^data: //" | tr -d "\r" | while IFS= read -r line || [ -n "$line" ]; do
  if command -v jq >/dev/null; then echo "$line" | jq -c '{id, tools: (.result.tools // [] | map(.name)), content: (.result.content[0].text // null | tostring | .[0:160]), error}'; else echo "$line" | cut -c1-300; fi
done
COUNT=$(grep -c '^data: {' "$STREAM" || true)
echo "== $COUNT JSON-RPC responses (expected 5)"
[ "$COUNT" -ge 5 ] && echo "PASS" || { echo "FAIL"; exit 1; }
