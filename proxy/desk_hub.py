# -*- coding: utf-8 -*-
"""5.2.7 长连接中枢（desk_hub）：一条 WebSocket ↔ longctx HTTP 代理（默认 8082）多路复用。

客户端（Open Skydive 的 chat-vision 传输层）只维持一条 WebSocket；
每个请求带 id，经中枢转成一次到 127.0.0.1:8082 的 HTTP POST，响应分块按 id 回推。

消息协议（JSON 文本帧）：
  C→S  {"type":"req","id":"1","path":"/v1/chat/completions","body":{...}}
       {"type":"cancel","id":"1"}
  S→C  {"type":"head","id":"1","status":200,"headers":{"content-type":"text/event-stream"}}
       {"type":"chunk","id":"1","data":"<base64>"}
       {"type":"end","id":"1"}  或  {"type":"error","id":"1","message":"..."}

启动：python -I -X utf8 proxy/desk_hub.py
环境变量：DESK_HUB_HOST/PORT（默认 127.0.0.1:8084）、DESK_HUB_UP_HOST/PORT（默认 127.0.0.1:8082）、
         DESK_HUB_LOG（默认同目录 desk_hub.log）
"""
import base64
import http.client
import json
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from realtime_relay import ws_recv_frame, ws_send_frame, ws_server_handshake  # noqa: E402

HOST = os.environ.get("DESK_HUB_HOST", "127.0.0.1")
PORT = int(os.environ.get("DESK_HUB_PORT", "8084"))
UP_HOST = os.environ.get("DESK_HUB_UP_HOST", "127.0.0.1")
UP_PORT = int(os.environ.get("DESK_HUB_UP_PORT", "8082"))
LOG_PATH = os.environ.get("DESK_HUB_LOG", os.path.join(os.path.dirname(os.path.abspath(__file__)), "desk_hub.log"))
_LOG_LOCK = threading.Lock()


def log(msg: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n"
    try:
        with _LOG_LOCK:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass


class HubConn:
    """一条客户端 WebSocket 连接：串行写 + 多个上游请求线程按 id 回推。"""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.lock = threading.Lock()
        self.active = {}      # id -> HTTPConnection（cancel 用）
        self.closed = False

    def send(self, obj: dict) -> None:
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with self.lock:
            if self.closed:
                return
            try:
                ws_send_frame(self.sock, 0x1, data)
            except Exception:
                self.closed = True

    def cancel(self, rid: str) -> None:
        c = self.active.get(rid)
        if c is not None:
            try:
                if c.sock is not None:
                    c.sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                c.close()
            except Exception:
                pass

    def close_all(self) -> None:
        for rid in list(self.active):
            self.cancel(rid)

    def handle_req(self, msg: dict) -> None:
        rid = str(msg.get("id") or "")
        path = str(msg.get("path") or "/v1/chat/completions")
        body = msg.get("body")
        if isinstance(body, str):
            raw = body.encode("utf-8")
        else:
            raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        t0 = time.time()
        nchunks = 0
        nbytes = 0
        xh = {}                                  # 5.2.7b 客户端控制头（X-Desk-Paths/X-Desk-Role 等）随 req 透传给 longctx
        rh = msg.get("headers")
        if isinstance(rh, dict):
            for hk, hv in rh.items():
                if isinstance(hk, str) and hk.lower().startswith("x-desk-") and isinstance(hv, (str, int, float)):
                    xh[hk] = str(hv)
        hdrs = {"Content-Type": "application/json", "Content-Length": str(len(raw))}
        hdrs.update(xh)
        c = http.client.HTTPConnection(UP_HOST, UP_PORT, timeout=600)
        self.active[rid] = c
        try:
            c.request("POST", path, body=raw, headers=hdrs)
            resp = c.getresponse()
            hdrs = {"content-type": resp.getheader("Content-Type") or "application/json"}
            for hk, hv in resp.getheaders():        # 5.2.7 透传 longctx 的 X-Desk-* 头（核对路等）
                if hk.lower().startswith("x-desk-"):
                    hdrs[hk.lower()] = hv
            self.send({"type": "head", "id": rid, "status": resp.status, "headers": hdrs})
            while True:
                chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(8192)
                if not chunk:
                    break
                nchunks += 1
                nbytes += len(chunk)
                self.send({"type": "chunk", "id": rid,
                           "data": base64.b64encode(chunk).decode("ascii")})
            self.send({"type": "end", "id": rid})
            vtag = " verify=" + hdrs["x-desk-verify"] if "x-desk-verify" in hdrs else ""
            log(f"req id={rid} {path} status={resp.status} {nbytes}B/{nchunks}ch{vtag} {round((time.time()-t0)*1000)}ms")
        except Exception as exc:
            self.send({"type": "error", "id": rid, "message": str(exc)})
            log(f"req id={rid} {path} ERROR {exc!r} {round((time.time()-t0)*1000)}ms")
        finally:
            self.active.pop(rid, None)
            try:
                c.close()
            except Exception:
                pass


def serve_client(sock: socket.socket, addr) -> None:
    try:
        sock.settimeout(None)
        if not ws_server_handshake(sock):
            try:
                sock.close()
            except Exception:
                pass
            return
        hc = HubConn(sock)
        log(f"ws connect {addr[0]}:{addr[1]}")
        while not hc.closed:
            frame = ws_recv_frame(sock)
            if frame is None:
                break
            opcode, payload, _fin = frame
            if opcode == 0x8:      # close
                break
            if opcode == 0x9:      # ping → pong
                with hc.lock:
                    try:
                        ws_send_frame(sock, 0xA, payload)
                    except Exception:
                        pass
                continue
            if opcode != 0x1:
                continue
            try:
                msg = json.loads(payload.decode("utf-8"))
            except Exception:
                continue
            if not isinstance(msg, dict):
                continue
            mtype = msg.get("type")
            if mtype == "req":
                t = threading.Thread(target=hc.handle_req, args=(msg,), daemon=True)
                t.start()
            elif mtype == "cancel":
                hc.cancel(str(msg.get("id") or ""))
            elif mtype == "ping":
                hc.send({"type": "pong"})
    except Exception as exc:
        log(f"client error {addr}: {exc!r}")
    finally:
        try:
            hc.closed = True
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass
        log(f"ws close {addr[0]}:{addr[1]}")


def main() -> int:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((HOST, PORT))
    srv.listen(16)
    log(f"desk_hub listening ws://{HOST}:{PORT} -> http://{UP_HOST}:{UP_PORT}")
    while True:
        try:
            sock, addr = srv.accept()
        except OSError:
            break
        threading.Thread(target=serve_client, args=(sock, addr), daemon=True).start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
