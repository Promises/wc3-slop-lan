#!/usr/bin/env python3
"""Over one webui connection: SendGameListing, then poll GetGameList, and print the GameList payload
(the games the client would show / JoinGameByGameName would match).

  webui_gamelist.py <port> <guid>
"""
import base64
import json
import os
import socket
import sys
import time

port, guid = int(sys.argv[1]), sys.argv[2]
key = base64.b64encode(os.urandom(16)).decode()
s = socket.create_connection(("127.0.0.1", port), timeout=10)
s.sendall((f"GET /webui-socket/{guid} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
           f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
buf = b""
while b"\r\n\r\n" not in buf:
    buf += s.recv(1)


def send(msg, pl=None):
    d = json.dumps({"type": "webui", "message": msg, "payload": pl or {}}).encode()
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


def pump(seconds):
    s.settimeout(1.0)
    end = time.time() + seconds
    while time.time() < end:
        try:
            h = readn(2)
        except (socket.timeout, EOFError):
            continue
        length = h[1] & 0x7f
        if length == 126:
            length = int.from_bytes(readn(2), "big")
        elif length == 127:
            length = int.from_bytes(readn(8), "big")
        data = readn(length) if length else b""
        if (h[0] & 0x0f) == 0x1:
            try:
                obj = json.loads(data)
            except Exception:
                continue
            mt = obj.get("messageType", "?")
            if mt in ("GameList", "GameListUpdate", "GameInfo") or "game" in json.dumps(obj).lower():
                print("  <-", mt, json.dumps(obj.get("payload", obj))[:600])
            else:
                print("  <-", mt)


send("SendGameListing")
pump(1.5)
for _ in range(4):
    send("GetGameList")
    pump(1.5)
s.close()
