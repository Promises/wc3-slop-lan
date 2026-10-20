#!/usr/bin/env python3
"""Send one webui message to a running Warcraft III client's menus socket, and drain replies briefly.

  webui_send.py <port> <guid> <message> [json-payload]   e.g. ... InitializeLocalNetProvider {}

The game serves ws://127.0.0.1:<port>/webui-socket/<guid>; messages are
{"type":"webui","message":<name>,"payload":<obj>}. Prints the messageType of each reply frame.
"""
import base64
import json
import os
import socket
import sys
import time

port, guid, message = int(sys.argv[1]), sys.argv[2], sys.argv[3]
payload = json.loads(sys.argv[4]) if len(sys.argv) > 4 else {}

key = base64.b64encode(os.urandom(16)).decode()
s = socket.create_connection(("127.0.0.1", port), timeout=10)
s.sendall((f"GET /webui-socket/{guid} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
           f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
buf = b""
while b"\r\n\r\n" not in buf:
    buf += s.recv(1)
print("handshake:", buf.split(b"\r\n", 1)[0].decode(errors="replace"))


def send(msg, pl):
    d = json.dumps({"type": "webui", "message": msg, "payload": pl}).encode()
    n = len(d); m = os.urandom(4); head = bytes([0x81])
    head += bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + n.to_bytes(2, "big")
    s.sendall(head + m + bytes(x ^ m[i % 4] for i, x in enumerate(d)))


def readn(n):
    out = b""
    while len(out) < n:
        c = s.recv(n - len(out))
        if not c:
            raise EOFError
        out += c
    return out


send(message, payload)
print("sent", message, json.dumps(payload))
s.settimeout(3.0)
end = time.time() + 3
try:
    while time.time() < end:
        h = readn(2); length = h[1] & 0x7f
        if length == 126:
            length = int.from_bytes(readn(2), "big")
        elif length == 127:
            length = int.from_bytes(readn(8), "big")
        data = readn(length) if length else b""
        if (h[0] & 0x0f) == 0x1:
            try:
                print("  <-", json.loads(data).get("messageType", "?"))
            except Exception:
                print("  <- (non-json frame)")
        elif (h[0] & 0x0f) == 0x8:
            break
except (EOFError, socket.timeout):
    pass
s.close()
