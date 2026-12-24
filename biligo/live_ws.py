"""B 站直播弹幕 WebSocket 客户端（纯标准库，不依赖第三方 WebSocket 库）。

流程：WBI 签名获取 token 与弹幕服务器 -> TLS WebSocket 握手 -> 二进制协议鉴权
-> 解析 zlib 压缩的 DANMU_MSG 广播。用 protover=2 请求 zlib，避免需要 Brotli。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import socket
import ssl
import struct
import threading
import time
import zlib
from typing import Any, Callable, Iterator

from .client import BilibiliClient, BilibiliError, _to_int

log = logging.getLogger(__name__)

_OP_HEARTBEAT = 2
_OP_HEARTBEAT_REPLY = 3
_OP_SEND_MSG = 5
_OP_AUTH = 7
_OP_AUTH_REPLY = 8


class LiveWsError(BilibiliError):
    pass


def _bili_packet(body: bytes, operation: int, protover: int = 1) -> bytes:
    return struct.pack(">IHHII", 16 + len(body), 16, protover, operation, 1) + body


def _decode_packets(data: bytes, out: list[dict[str, Any]], auth: list[int]) -> None:
    pos = 0
    size = len(data)
    while pos + 16 <= size:
        packet_len, header_len, protover, operation, _seq = struct.unpack_from(">IHHII", data, pos)
        if packet_len < 16 or pos + packet_len > size:
            break
        body = data[pos + header_len : pos + packet_len]
        pos += packet_len
        if protover in (2, 3):
            try:
                decompressed = zlib.decompress(body)
            except zlib.error:
                try:
                    decompressed = zlib.decompress(body, -zlib.MAX_WBITS)
                except zlib.error:
                    continue
            _decode_packets(decompressed, out, auth)
            continue
        if operation == _OP_SEND_MSG:
            try:
                event = json.loads(body.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(event, dict):
                out.append(event)
        elif operation == _OP_AUTH_REPLY:
            try:
                payload = json.loads(body.decode("utf-8", "replace"))
                auth.append(int(payload.get("code", -1)))
            except (ValueError, TypeError):
                auth.append(-1)


def _convert_danmu(event: dict[str, Any]) -> dict[str, Any] | None:
    info = event.get("info")
    if not isinstance(info, list) or len(info) < 2:
        return None
    text = str(info[1] or "").strip()
    if not text:
        return None
    meta = info[0] if isinstance(info[0], list) else []
    user = info[2] if len(info) > 2 and isinstance(info[2], list) else []
    uid = str(user[0]) if len(user) > 0 else ""
    nickname = str(user[1]) if len(user) > 1 else ""
    is_admin = bool(_to_int(user[2], 0)) if len(user) > 2 else False
    timestamp_ms = _to_int(meta[4], 0) if len(meta) > 4 else 0
    if timestamp_ms > 0:
        timeline = time.strftime("%H:%M:%S", time.localtime(timestamp_ms / 1000.0))
    else:
        timeline = time.strftime("%H:%M:%S")
    dm_type = 1 if (len(meta) > 12 and _to_int(meta[12], 0) == 1) else 0
    return {
        "uid": uid,
        "nickname": nickname,
        "text": text,
        "timeline": timeline,
        "dm_type": dm_type,
        "is_admin": is_admin,
    }


class LiveDanmakuStream:
    """连接一个直播间的弹幕 WebSocket，返回实时弹幕字典。"""

    def __init__(self, cookie: str, room_id: int, timeout: float = 10.0) -> None:
        self.cookie = cookie
        self.room_id = int(room_id)
        self.timeout = max(4.0, float(timeout))
        self._sock: ssl.SSLSocket | socket.socket | None = None
        self._buffer = b""
        self._send_lock = threading.Lock()
        self._closed = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None

    # ------------------------------------------------------------------ 连接
    def _handshake(self, host: str, port: int) -> Any:
        raw = socket.create_connection((host, port), timeout=self.timeout)
        context = ssl.create_default_context()
        sock = context.wrap_socket(raw, server_hostname=host)
        sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        from .client import DEFAULT_USER_AGENT

        request = (
            f"GET /sub HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"Origin: https://live.bilibili.com\r\n"
            f"User-Agent: {DEFAULT_USER_AGENT}\r\n\r\n"
        )
        sock.sendall(request.encode("ascii"))
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = sock.recv(4096)
            if not chunk:
                raise LiveWsError("弹幕服务器在握手阶段断开连接")
            buffer += chunk
            if len(buffer) > 16384:
                raise LiveWsError("握手响应过大")
        head, rest = buffer.split(b"\r\n\r\n", 1)
        status_line = head.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        if " 101 " not in status_line:
            raise LiveWsError(f"弹幕服务器拒绝握手：{status_line}")
        self._buffer = rest
        return sock

    def _connect(self) -> None:
        client = BilibiliClient(self.cookie, timeout=self.timeout)
        info = client.get_live_danmu_info(self.room_id)
        token = str(info.get("token") or "")
        hosts = info.get("hosts") or []
        last_error: Exception | None = None
        sock = None
        for host_info in hosts[:3]:
            host = str(host_info.get("host") or "")
            port = int(host_info.get("wss_port") or 2245)
            if not host:
                continue
            try:
                sock = self._handshake(host, port)
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                continue
        if sock is None:
            raise LiveWsError(f"无法连接弹幕服务器：{last_error or '未知错误'}")
        self._sock = sock
        self._closed.clear()
        auth_body = json.dumps(
            {
                "uid": 0,
                "roomid": self.room_id,
                "protover": 2,
                "buvid": "",
                "platform": "web",
                "type": 2,
                "key": token,
            }
        ).encode("utf-8")
        self._send_bili_packet(auth_body, _OP_AUTH)
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, name=f"live-ws-hb-{self.room_id}", daemon=True
        )
        self._heartbeat_thread.start()

    def _send_ws(self, payload: bytes, opcode: int = 2) -> None:
        sock = self._sock
        if sock is None:
            raise LiveWsError("连接已关闭")
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        header += mask
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        with self._send_lock:
            sock.sendall(bytes(header) + masked)

    def _send_bili_packet(self, body: bytes, operation: int, protover: int = 1) -> None:
        self._send_ws(_bili_packet(body, operation, protover), opcode=2)

    def _heartbeat_loop(self) -> None:
        while not self._closed.wait(20.0):
            try:
                self._send_bili_packet(b"[object Object]", _OP_HEARTBEAT)
            except Exception:  # noqa: BLE001
                return

    # ------------------------------------------------------------------ 接收
    def _recv_exact(self, sock: Any, length: int) -> bytes:
        data = bytearray()
        while len(data) < length:
            chunk = sock.recv(length - len(data))
            if not chunk:
                raise LiveWsError("弹幕连接已断开")
            data += chunk
        return bytes(data)

    def _fill_buffer(self, sock: Any, needed: int) -> None:
        while len(self._buffer) < needed:
            chunk = sock.recv(65536)
            if not chunk:
                raise LiveWsError("弹幕连接已断开")
            self._buffer += chunk
            if len(self._buffer) > 8 * 1024 * 1024:
                raise LiveWsError("弹幕数据包异常过大")

    def _recv_frame(self, sock: Any) -> tuple[int, bytes]:
        self._fill_buffer(sock, 2)
        b0, b1 = self._buffer[0], self._buffer[1]
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        offset = 2
        if length == 126:
            self._fill_buffer(sock, 4)
            length = struct.unpack(">H", self._buffer[2:4])[0]
            offset = 4
        elif length == 127:
            self._fill_buffer(sock, 10)
            length = struct.unpack(">Q", self._buffer[2:10])[0]
            offset = 10
        if length > 8 * 1024 * 1024:
            raise LiveWsError("弹幕数据包异常过大")
        mask = b""
        if masked:
            self._fill_buffer(sock, offset + 4)
            mask = self._buffer[offset : offset + 4]
            offset += 4
        self._fill_buffer(sock, offset + length)
        payload = self._buffer[offset : offset + length]
        self._buffer = self._buffer[offset + length :]
        if masked:
            payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        return opcode, payload

    def iter_items(self, stop: threading.Event | None = None, on_connected: Callable[[], None] | None = None) -> Iterator[dict[str, Any]]:
        """连接并持续产出实时弹幕；stop 置位或连接断开时结束迭代。"""
        self._connect()
        assert self._sock is not None
        sock = self._sock
        sock.settimeout(1.5)
        connected_notified = False
        try:
            while not (stop is not None and stop.is_set()) and not self._closed.is_set():
                try:
                    opcode, payload = self._recv_frame(sock)
                except (socket.timeout, TimeoutError):
                    continue
                except (OSError, ssl.SSLError) as exc:
                    raise LiveWsError(f"弹幕连接中断：{exc}") from exc
                if opcode == 9:  # WebSocket ping -> pong
                    try:
                        self._send_ws(payload, opcode=10)
                    except Exception:  # noqa: BLE001
                        pass
                    continue
                if opcode == 8:
                    raise LiveWsError("弹幕服务器关闭了连接")
                if opcode not in (1, 2):
                    continue
                events: list[dict[str, Any]] = []
                auth_codes: list[int] = []
                _decode_packets(payload, events, auth_codes)
                if auth_codes:
                    if auth_codes[0] != 0:
                        raise LiveWsError(f"弹幕鉴权失败（code={auth_codes[0]}）")
                    if not connected_notified:
                        connected_notified = True
                        if callable(on_connected):
                            try:
                                on_connected()
                            except Exception:  # noqa: BLE001
                                pass
                for event in events:
                    cmd = str(event.get("cmd") or "")
                    if cmd.startswith("DANMU_MSG"):
                        message = _convert_danmu(event)
                        if message is not None:
                            yield message
        finally:
            self.close()

    def close(self) -> None:
        self._closed.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def fetch_recent_via_history(client: BilibiliClient, room_id: int, limit: int = 60) -> list[dict[str, Any]]:
    """轮询历史接口的兜底方案（WebSocket 不可用时使用）。"""
    items = client.get_room_history(int(room_id), limit)
    return [
        {
            "uid": item.uid,
            "nickname": item.nickname,
            "text": item.text,
            "timeline": item.timeline,
            "dm_type": item.dm_type,
            "is_admin": item.is_admin,
        }
        for item in items
    ]
