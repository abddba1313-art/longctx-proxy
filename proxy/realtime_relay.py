# -*- coding: utf-8 -*-
"""3.65-dev：Qwen-Omni-Realtime WebSocket 转发适配器（longctx 实时全模态接口层）。

上游协议（阿里云百炼 Qwen-Omni-Realtime WebSocket，2026-12 文档）：
  wss://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime?model=qwen3.8-omni-flash-realtime
  握手头 Authorization: Bearer <API_KEY>
  流程：session.created → session.update → session.updated → input_audio_buffer.append / response.create
        → response.text.delta / response.audio.delta / response.audio_transcript.delta → response.done
  事件名与 OpenAI Realtime 同构；本模块只做「双向转发 + 旁路 tap」，不做切段/压缩（实时模型自带 VAD/双工）。

事件映射到 longctx duplex event v0：
  c2s: input_audio_buffer.append → audio.append；response.cancel → cancel；conversation.item.create → inject
  s2c: response.text.delta / response.audio.delta / response.audio_transcript.delta → response.delta；
       response.done → response.done；session.* → session；error → error；其余 → other
"""
import argparse
import base64
import hashlib
import json
import os
import socket
import sys
import threading
import time

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

# 上游事件名 → duplex event v0 名字
V0_MAP = {
    "input_audio_buffer.append": "audio.append",
    "input_audio_buffer.commit": "audio.commit",
    "response.cancel": "cancel",
    "conversation.item.create": "inject",
    "session.update": "session",
    "session.created": "session",
    "session.updated": "session",
    "response.text.delta": "response.delta",
    "response.audio.delta": "response.delta",
    "response.audio_transcript.delta": "response.delta",
    "response.done": "response.done",
    "error": "error",
}


def v0_event_name(etype: str) -> str:
    """把上游事件名映射到 longctx duplex event v0 名字（未知 → 'other'）。"""
    t = str(etype or "")
    if t in V0_MAP:
        return V0_MAP[t]
    if t.startswith("response."):
        return "response.other"
    if t.startswith("input_audio_buffer."):
        return "audio.other"
    if t.startswith("session."):
        return "session"
    return "other"


def build_upstream_url(workspace: str, model: str = "qwen3.8-omni-flash-realtime",
                       region: str = "cn-beijing") -> str:
    """业务空间专属域名（qwen3.8-omni-flash-realtime 必须用）。"""
    return (f"wss://{workspace}.{region}.maas.aliyuncs.com"
            f"/api-ws/v1/realtime?model={model}")


def ws_accept_value(key: str) -> str:
    return base64.b64encode(
        hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")


def _recv_exact(conn, n: int):
    buf = b""
    while len(buf) < n:
        ch = conn.recv(n - len(buf))
        if not ch:
            return None
        buf += ch
    return buf


def ws_server_handshake(conn) -> bool:
    """最小 RFC6455 服务端握手：读 HTTP 升级请求，回 101。"""
    data = b""
    while b"\r\n\r\n" not in data and len(data) < 65536:
        ch = conn.recv(4096)
        if not ch:
            return False
        data += ch
    head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
    lines = head.split("\r\n")
    if "upgrade" not in head.lower():
        return False
    key = ""
    for ln in lines[1:]:
        if ln.lower().startswith("sec-websocket-key:"):
            key = ln.split(":", 1)[1].strip()
    if not key:
        return False
    resp = ("HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {ws_accept_value(key)}\r\n\r\n")
    conn.sendall(resp.encode("latin-1"))
    return True


def ws_recv_frame(conn):
    """返回 (opcode, payload, fin) 或 None（连接断）。"""
    hdr = _recv_exact(conn, 2)
    if not hdr:
        return None
    b1, b2 = hdr[0], hdr[1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    ln = b2 & 0x7F
    if ln == 126:
        ext = _recv_exact(conn, 2)
        if not ext:
            return None
        ln = int.from_bytes(ext, "big")
    elif ln == 127:
        ext = _recv_exact(conn, 8)
        if not ext:
            return None
        ln = int.from_bytes(ext, "big")
    mask = _recv_exact(conn, 4) if masked else None
    payload = _recv_exact(conn, ln) if ln else b""
    if payload is None:
        return None
    if masked and mask:
        payload = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
    return opcode, payload, fin


def ws_send_frame(conn, opcode: int, payload: bytes = b"") -> None:
    hdr = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        hdr.append(n)
    elif n < 65536:
        hdr.append(126)
        hdr += n.to_bytes(2, "big")
    else:
        hdr.append(127)
        hdr += n.to_bytes(8, "big")
    conn.sendall(bytes(hdr) + payload)


class RealtimeRelay:
    """WebSocket 转发：客户端 ↔ 本机 ↔ 上游实时模型；旁路 tap 事件计数/日志。"""

    def __init__(self, listen_host="127.0.0.1", listen_port=8083,
                 upstream_url="", api_key="", log_path="", verbose=True):
        self.listen_host = listen_host
        self.listen_port = listen_port
        self.upstream_url = upstream_url
        self.api_key = api_key
        self.log_path = log_path
        self.verbose = verbose
        self.counts: dict = {}
        self._lock = threading.Lock()
        self._srv = None

    def _log(self, msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        if self.verbose:
            print(line, flush=True)
        if self.log_path:
            try:
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass

    def _tap(self, direction: str, payload, is_text: bool) -> None:
        if not is_text:
            return
        try:
            ev = json.loads(payload)
        except Exception:
            return
        if not isinstance(ev, dict):
            return
        t = str(ev.get("type") or "")
        v0 = v0_event_name(t)
        with self._lock:
            self.counts[t] = self.counts.get(t, 0) + 1
        self._log(f"realtime {direction} type={t} v0={v0}")

    def _handle_client(self, conn, addr) -> None:
        try:
            if not ws_server_handshake(conn):
                conn.close()
                return
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            import websocket
            hdr = [f"Authorization: Bearer {self.api_key}"] if self.api_key else []
            up = websocket.create_connection(self.upstream_url, header=hdr, timeout=30)
            try:
                up.settimeout(None)
            except Exception:
                pass
        except Exception as exc:
            self._log(f"realtime 上游连接失败：{exc}")
            try:
                ws_send_frame(conn, 8, b"")
                conn.close()
            except Exception:
                pass
            return
        self._log(f"realtime 会话开始 {addr[0]}:{addr[1]} -> {self.upstream_url}")
        stop = threading.Event()

        def c2u():
            try:
                while not stop.is_set():
                    fr = ws_recv_frame(conn)
                    if fr is None:
                        break
                    op, payload, _fin = fr
                    if op == 8:
                        break
                    if op == 9:
                        try:
                            ws_send_frame(conn, 10, payload)
                        except Exception:
                            pass
                        continue
                    if op not in (1, 2):
                        continue
                    try:
                        up.send(payload.decode("utf-8") if op == 1 else payload)
                    except Exception:
                        break
                    self._tap("c2s", payload.decode("utf-8", "replace")
                              if op == 1 else payload, op == 1)
            finally:
                stop.set()
                try:
                    up.close()
                except Exception:
                    pass

        def u2c():
            try:
                while not stop.is_set():
                    try:
                        msg = up.recv()
                    except Exception:
                        break
                    if msg is None or msg == b"" or msg == "":
                        break
                    if isinstance(msg, bytes):
                        ws_send_frame(conn, 2, msg)
                        self._tap("s2c", msg, False)
                    else:
                        ws_send_frame(conn, 1, msg.encode("utf-8"))
                        self._tap("s2c", msg, True)
            except Exception:
                pass
            finally:
                stop.set()
                try:
                    ws_send_frame(conn, 8, b"")
                except Exception:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass

        t1 = threading.Thread(target=c2u, daemon=True)
        t2 = threading.Thread(target=u2c, daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        try:
            conn.close()
        except Exception:
            pass
        self._log("realtime 会话结束")

    def start(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.listen_host, self.listen_port))
        srv.listen(16)
        self._srv = srv
        self._log(f"realtime relay listening on ws://{self.listen_host}:"
                  f"{self.listen_port} -> {self.upstream_url}")
        while True:
            try:
                conn, addr = srv.accept()
            except OSError:
                break
            threading.Thread(target=self._handle_client,
                             args=(conn, addr), daemon=True).start()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Qwen-Omni-Realtime WebSocket 转发适配器")
    ap.add_argument("--listen", default=os.environ.get("PROXY_REALTIME_LISTEN",
                                                      "127.0.0.1:8083"))
    ap.add_argument("--upstream", default=os.environ.get("PROXY_REALTIME_UPSTREAM", ""))
    ap.add_argument("--key", default=os.environ.get("PROXY_REALTIME_KEY", ""))
    ap.add_argument("--log", default=os.environ.get("PROXY_REALTIME_LOG", ""))
    a = ap.parse_args(argv)
    host, _, port = a.listen.rpartition(":")
    if not host:
        host, port = "127.0.0.1", a.listen
    if not a.upstream:
        print("缺少 --upstream（wss://{WorkspaceId}.cn-beijing.maas.aliyuncs.com"
              "/api-ws/v1/realtime?model=qwen3.8-omni-flash-realtime）")
        return 2
    relay = RealtimeRelay(host, int(port), a.upstream, a.key, a.log)
    relay.start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
