"""B 站直播弹幕客户端（仅用标准库，无需 requests）。

负责：Cookie 解析、CSRF（bili_jct）提取、真实房间号解析、发送弹幕、
以及把 B 站返回码翻译成看得懂的提示。
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

API_SEND = "https://api.live.bilibili.com/msg/send"
API_ROOM_INIT = "https://api.live.bilibili.com/room/v1/Room/room_init"
API_ROOM_INFO = "https://api.live.bilibili.com/room/v1/Room/get_info"
API_ANCHOR_INFO = "https://api.live.bilibili.com/live_user/v1/UserInfo/get_anchor_in_room"
API_NAV = "https://api.bilibili.com/x/web-interface/nav"
API_DM_CONFIG = "https://api.live.bilibili.com/xlive/web-room/v1/dM/GetDMConfigByGroup"
API_USER_INFO = "https://api.live.bilibili.com/xlive/web-room/v1/index/getInfoByUser"
API_EMOTICONS = "https://api.live.bilibili.com/xlive/web-ucenter/v2/emoticon/GetEmoticons"
API_HISTORY = "https://api.live.bilibili.com/xlive/web-room/v1/dM/gethistory"
API_QR_GENERATE = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
API_QR_POLL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
API_LIVE_PLAY_INFO = "https://api.live.bilibili.com/xlive/web-room/v2/index/getRoomPlayInfo"
API_VIDEO_VIEW = "https://api.bilibili.com/x/web-interface/view"
API_VIDEO_PLAYURL = "https://api.bilibili.com/x/player/playurl"
API_SEASON_ARCHIVES = "https://api.bilibili.com/x/polymer/web-space/seasons_archives_list"
API_LIVE_DANMU_INFO = "https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 常见返回码 -> 人话解释
CODE_HINTS: dict[int, str] = {
    0: "发送成功",
    -101: "未登录或登录已过期，请重新复制 Cookie 里的 SESSDATA",
    -111: "CSRF 校验失败，Cookie 里的 bili_jct 缺失或与登录态不匹配",
    -400: "请求被拒绝（常见原因：Cookie 已失效、账号受限或弹幕内容含屏蔽词）",
    -403: "没有发言权限或被风控",
    -500: "未达到使用条件（如顶部/底部弹幕、专属颜色需要舰长）或服务器异常",
    -509: "请求太频繁被限流，请调大发送间隔",
    10030: "弹幕内容不被接受（常见原因：含屏蔽词、超长或账号等级不足）",
    10031: "发送过于频繁，请调大发送间隔",
    1003212: "弹幕超出长度限制",
    10065107: "该颜色不可用（可能需要舰长/提督等身份）",
}

# 这些错误重试没有意义，发送线程应直接停下
FATAL_CODES = frozenset({-101, -111})

POSITION_ROLLING = 1
POSITION_BOTTOM = 4
POSITION_TOP = 5


class BilibiliError(Exception):
    """B 站接口调用失败的基类。"""


class NetworkError(BilibiliError):
    """网络层错误：超时、DNS、连接被重置等。"""


class ApiError(BilibiliError):
    """接口返回了错误 HTTP 状态或非 JSON 内容。"""

    def __init__(self, message: str, status: int = 0, payload: Any = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload
        self.body = body


@dataclass
class SendResult:
    ok: bool
    code: int
    message: str
    hint: str = ""
    raw: Any = None

    @property
    def fatal(self) -> bool:
        return self.code in FATAL_CODES

    @property
    def detail(self) -> str:
        text = f"{self.message}（code={self.code}）"
        if self.hint:
            text += f" —— {self.hint}"
        return text


@dataclass
class RoomInfo:
    room_id: int
    short_id: int = 0
    title: str = ""
    anchor: str = ""
    live_status: int = 0
    area: str = ""
    online: int = 0

    @property
    def live_text(self) -> str:
        return "直播中" if self.live_status == 1 else "未开播"


@dataclass
class HistoryDanmaku:
    """直播间最近弹幕（用于 +1 / 复读）。"""

    uid: str
    nickname: str
    text: str
    timeline: str = ""
    dm_type: int = 0
    is_admin: bool = False


@dataclass
class LoginStatus:
    """Cookie 登录态；``known`` 为 False 表示网络失败、无法判断。"""

    known: bool = False
    logged_in: bool = False
    uname: str = ""
    uid: str = ""
    message: str = ""

    @property
    def display(self) -> str:
        if not self.logged_in:
            return "未登录"
        return f"{self.uname}（UID {self.uid}）" if self.uname else f"已登录（UID {self.uid}）"


@dataclass
class LivePlayInfo:
    """直播间可播放地址（优先 HLS / H.264，Qt 内置播放器可直接播放）。"""

    available: bool
    room_id: int = 0
    url: str = ""
    protocol: str = ""
    format: str = ""
    qn: int = 0
    qn_desc: str = ""
    message: str = ""


@dataclass
class LiveStreams:
    """直播间的可播放/可录制流集合。"""

    available: bool
    room_id: int = 0
    play_url: str = ""
    play_protocol: str = ""
    play_format: str = ""
    record_url: str = ""
    record_protocol: str = ""
    record_format: str = ""
    qn: int = 0
    qn_desc: str = ""
    message: str = ""


@dataclass
class VideoPage:
    index: int
    cid: int
    title: str = ""
    duration: int = 0


@dataclass
class VideoSeason:
    season_id: int = 0
    mid: int = 0
    title: str = ""
    cover: str = ""
    ep_count: int = 0


@dataclass
class VideoInfo:
    bvid: str
    aid: int = 0
    cid: int = 0
    title: str = ""
    cover: str = ""
    duration: int = 0
    desc: str = ""
    owner_mid: int = 0
    owner_name: str = ""
    pages: list[VideoPage] = field(default_factory=list)
    season: VideoSeason | None = None


@dataclass
class VideoStream:
    id: int
    url: str
    backup_urls: list[str] = field(default_factory=list)
    bandwidth: int = 0
    codecs: str = ""
    width: int = 0
    height: int = 0
    mime_type: str = ""
    size: int = 0


@dataclass
class AudioStream:
    id: int
    url: str
    backup_urls: list[str] = field(default_factory=list)
    bandwidth: int = 0
    codecs: str = ""
    mime_type: str = ""


@dataclass
class PlayStreams:
    quality: int = 0
    accept_quality: list[int] = field(default_factory=list)
    accept_desc: list[str] = field(default_factory=list)
    videos: list[VideoStream] = field(default_factory=list)
    audios: list[AudioStream] = field(default_factory=list)
    durls: list[VideoStream] = field(default_factory=list)
    fetched: bool = True
    message: str = ""


@dataclass
class SeasonArchive:
    bvid: str
    aid: int = 0
    title: str = ""
    cover: str = ""
    duration: int = 0
    pubdate: int = 0
    index: int = 0


@dataclass
class SeasonResult:
    season_id: int = 0
    mid: int = 0
    title: str = ""
    cover: str = ""
    total: int = 0
    archives: list[SeasonArchive] = field(default_factory=list)
    message: str = ""


@dataclass
class QrLoginStatus:
    """扫码登录轮询结果：waiting / scanned / expired / success / error / network_error。"""

    state: str
    code: int = 0
    message: str = ""
    cookie: str = ""
    refresh_token: str = ""


@dataclass
class DanmakuOption:
    """一种可用的弹幕颜色或显示模式。"""

    value: int
    name: str
    enabled: bool = True


@dataclass
class DanmakuConfig:
    """当前账号在该直播间可用的颜色和模式（由 B 站接口返回）。"""

    modes: list[DanmakuOption] = field(default_factory=list)
    colors: list[DanmakuOption] = field(default_factory=list)
    guard_level: int = 0
    fetched: bool = False
    message: str = ""

    @property
    def enabled_modes(self) -> list[DanmakuOption]:
        return [item for item in self.modes if item.enabled]

    @property
    def enabled_colors(self) -> list[DanmakuOption]:
        return [item for item in self.colors if item.enabled]

    @property
    def guard_text(self) -> str:
        return {1: "总督", 2: "提督", 3: "舰长"}.get(self.guard_level, "普通用户")


@dataclass
class Emoticon:
    """一个直播间表情。"""

    unique: str
    name: str
    emoji: str
    url: str
    perm: bool
    pkg_name: str = ""
    unlock_text: str = ""
    is_dynamic: bool = False
    combinable: bool = False


@dataclass
class EmoticonPackage:
    pkg_id: int
    name: str
    perm: bool
    emoticons: list[Emoticon] = field(default_factory=list)
    pkg_type: int = 1


@dataclass
class ParsedCookie:
    values: dict[str, str] = field(default_factory=dict)

    @property
    def sessdata(self) -> str:
        return self.values.get("SESSDATA", "")

    @property
    def csrf(self) -> str:
        return self.values.get("bili_jct", "")

    @property
    def uid(self) -> str:
        return self.values.get("DedeUserID", "")


def parse_cookie(raw: str) -> dict[str, str]:
    """把浏览器里复制的 Cookie 字符串切成字典（允许换行、分号分隔）。"""
    text = (raw or "").strip()
    if text.lower().startswith("cookie:"):
        text = text[7:]
    cookies: dict[str, str] = {}
    for chunk in text.replace("\r", ";").replace("\n", ";").split(";"):
        chunk = chunk.strip()
        if chunk.lower().startswith("cookie:"):
            chunk = chunk[7:].strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name = name.strip()
        if name:
            cookies[name] = value.strip()
    return cookies


def cookie_warnings(raw: str) -> list[str]:
    """检查 Cookie 是否足以发送弹幕，返回给界面显示的提示。"""
    parsed = parse_cookie(raw)
    if not parsed:
        return ["还没有填写 Cookie，请先在浏览器登录 B 站后复制粘贴。"]
    warnings: list[str] = []
    if not parsed.get("SESSDATA"):
        warnings.append("缺少 SESSDATA，说明 Cookie 里没有登录态")
    if not parsed.get("bili_jct"):
        warnings.append("缺少 bili_jct（发送弹幕必需的 CSRF 令牌）")
    return warnings


MASK = "••••••••"


def mask_cookie(raw: str) -> str:
    """把 Cookie 值替换成圆点，只保留常用键名，便于界面默认打码显示。"""
    parsed = parse_cookie(raw)
    if not parsed:
        return ""
    important = [name for name in ("SESSDATA", "bili_jct", "DedeUserID") if name in parsed]
    parts = [f"{name}={MASK}" for name in important]
    rest = len(parsed) - len(important)
    if parts:
        text = "   ".join(parts)
        if rest:
            text += f"   （另有 {rest} 项已隐藏）"
        return text
    return f"（{len(parsed)} 项 Cookie 已隐藏）"


class BilibiliClient:
    """封装弹幕发送所需的 HTTP 细节。"""

    def __init__(
        self,
        cookie: str,
        timeout: float = 5.0,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.cookie = (cookie or "").strip()
        self.timeout = max(1.0, float(timeout))
        self.user_agent = user_agent
        self.parsed = ParsedCookie(parse_cookie(self.cookie))

    # ------------------------------------------------------------------ 属性
    @property
    def csrf(self) -> str:
        return self.parsed.csrf

    @property
    def uid(self) -> str:
        return self.parsed.uid

    @property
    def has_login(self) -> bool:
        return bool(self.parsed.sessdata)

    # -------------------------------------------------------------- HTTP 层
    def _open_with_headers(
        self, url: str, data: bytes | None = None, referer: str | None = None
    ) -> tuple[bytes, Any]:
        """返回响应体与响应头，用于需要读取 Set-Cookie 的登录接口。"""
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": referer or "https://live.bilibili.com/",
        }
        if self.cookie:
            headers["Cookie"] = self.cookie
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
            headers["Origin"] = "https://live.bilibili.com"
        request = urllib.request.Request(
            url, data=data, headers=headers, method="POST" if data is not None else "GET"
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read(), getattr(response, "headers", None)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            raise ApiError(
                f"HTTP {exc.code}", status=exc.code, payload=_maybe_json(body), body=body
            ) from exc
        except urllib.error.URLError as exc:
            raise NetworkError(f"网络不可用：{getattr(exc, 'reason', exc)}") from exc
        except TimeoutError as exc:
            raise NetworkError("请求超时") from exc

    def _open(self, url: str, data: bytes | None = None, referer: str | None = None) -> bytes:
        body, _headers = self._open_with_headers(url, data=data, referer=referer)
        return body

    def _json(self, url: str, data: bytes | None = None, referer: str | None = None) -> dict[str, Any]:
        body = self._open(url, data=data, referer=referer)
        return self._decode_json(body)

    # ------------------------------------------------------------------ 接口
    def check_login(self) -> LoginStatus:
        """用 nav 接口确认 Cookie 是否仍然有效（只读请求，不会发弹幕）。"""
        try:
            data = self._json(API_NAV, referer="https://www.bilibili.com/")
        except BilibiliError as exc:
            return LoginStatus(known=False, message=str(exc))

        payload = data.get("data") or {}
        code = _to_int(data.get("code"), -1)
        logged_in = code == 0 and bool(payload.get("isLogin"))
        message = str(data.get("message") or "")
        if not logged_in and not message:
            message = "Cookie 已失效或未登录"
        return LoginStatus(
            known=True,
            logged_in=logged_in,
            uname=str(payload.get("uname") or ""),
            uid=str(payload.get("mid") or ""),
            message=message,
        )

    def _decode_json(self, body: bytes) -> dict[str, Any]:
        text = body.decode("utf-8", "replace")
        payload = _maybe_json(text)
        if not isinstance(payload, dict):
            raise ApiError("接口返回了非 JSON 内容", body=text, payload=None)
        return payload

    def get_danmaku_config(self, room_id: int) -> DanmakuConfig:
        """获取当前账号在该直播间能用的颜色和模式（顶部/底部、彩色都有身份门槛）。"""
        try:
            data = self._json(f"{API_DM_CONFIG}?room_id={int(room_id)}")
        except BilibiliError as exc:
            return DanmakuConfig(fetched=False, message=str(exc))
        code = _to_int(data.get("code"), -1)
        message = str(data.get("message") or data.get("msg") or "")
        payload = data.get("data")
        if code != 0 or not isinstance(payload, dict):
            return DanmakuConfig(fetched=False, message=message or f"接口返回异常（code={code}）")

        modes: list[DanmakuOption] = []
        for item in payload.get("mode") or []:
            value = _to_int(item.get("mode"), 0)
            if value <= 0:
                continue
            modes.append(
                DanmakuOption(value, str(item.get("name") or f"模式{value}"), _to_int(item.get("status"), 1) == 1)
            )

        colors: list[DanmakuOption] = []
        seen: set[int] = set()
        for group in payload.get("group") or []:
            for item in group.get("color") or []:
                value = _to_int(item.get("color"), 0)
                if value in seen:
                    continue
                seen.add(value)
                colors.append(
                    DanmakuOption(value, str(item.get("name") or f"#{value:06x}"), _to_int(item.get("status"), 1) == 1)
                )

        if not modes:
            modes = [DanmakuOption(POSITION_ROLLING, "滚动", True)]
        if not colors:
            colors = [DanmakuOption(16777215, "白色", True)]
        return DanmakuConfig(
            modes, colors, guard_level=self.get_guard_level(room_id), fetched=True, message=message
        )

    # ------------------------------------------------------------- 直播弹幕 WebSocket 凭据
    _WBI_TAB = [
        46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49, 33, 9, 42, 19,
        29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
        22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
    ]

    def _wbi_mixin_key(self) -> str:
        cached = getattr(self, "_wbi_cache", None)
        if cached and time.time() - cached[0] < 3600:
            return cached[1]
        nav = self._json(f"{API_NAV}?web_location=333.1007", referer="https://www.bilibili.com/")
        wbi = ((nav.get("data") or {}).get("wbi_img") or {})
        img_url = str(wbi.get("img_url") or "")
        sub_url = str(wbi.get("sub_url") or "")
        if not img_url or not sub_url:
            raise ApiError("无法获取 B 站 WBI 签名密钥")
        raw = img_url.rsplit("/", 1)[-1].split(".")[0] + sub_url.rsplit("/", 1)[-1].split(".")[0]
        if len(raw) < 64:
            raise ApiError("B 站 WBI 密钥格式异常")
        mixin = "".join(raw[i] for i in self._WBI_TAB if i < len(raw))[:32]
        self._wbi_cache = (time.time(), mixin)
        return mixin

    def wbi_sign(self, params: dict[str, Any]) -> dict[str, Any]:
        import hashlib

        signed = {str(k): str(v) for k, v in params.items()}
        signed["wts"] = str(int(time.time()))
        query = urllib.parse.urlencode(sorted(signed.items()))
        signed["w_rid"] = hashlib.md5((query + self._wbi_mixin_key()).encode("utf-8")).hexdigest()
        return signed

    def get_live_danmu_info(self, room_id: int) -> dict[str, Any]:
        """获取直播间弹幕 WebSocket 的 token 与服务器列表（WBI 签名）。"""
        params = self.wbi_sign({"id": int(room_id), "type": 0, "web_location": "444.8"})
        data = self._json(
            f"{API_LIVE_DANMU_INFO}?{urllib.parse.urlencode(sorted(params.items()))}",
            referer=f"https://live.bilibili.com/{int(room_id)}",
        )
        code = _to_int(data.get("code"), -1)
        if code != 0:
            raise ApiError(str(data.get("message") or f"获取弹幕服务器失败（code={code}）"), payload=data)
        payload = data.get("data") or {}
        token = str(payload.get("token") or "")
        hosts = []
        for item in payload.get("host_list") or []:
            host = str(item.get("host") or "")
            if not host:
                continue
            hosts.append(
                {
                    "host": host,
                    "wss_port": _to_int(item.get("wss_port"), 2245),
                    "ws_port": _to_int(item.get("ws_port"), 2244),
                }
            )
        if not token or not hosts:
            raise ApiError("弹幕服务器信息为空")
        return {"token": token, "hosts": hosts}

    # ------------------------------------------------------------- 直播观看
    _LIVE_ALLOWED_CODECS = ("avc", "h264")

    def get_live_streams(self, room_id: int, qn: int = 10000) -> LiveStreams:
        """获取直播间可用流：播放优先 HLS，录制优先 FLV。"""
        rid = int(room_id)
        query = urllib.parse.urlencode(
            {
                "room_id": rid,
                "protocol": "0,1",
                "format": "0,1,2",
                "codec": "0,1",
                "qn": int(qn),
                "platform": "web",
                "ptype": 8,
                "dolby": 5,
                "panorama": 1,
            }
        )
        try:
            data = self._json(
                f"{API_LIVE_PLAY_INFO}?{query}", referer=f"https://live.bilibili.com/{rid}"
            )
        except BilibiliError as exc:
            return LiveStreams(available=False, room_id=rid, message=str(exc))
        code = _to_int(data.get("code"), -1)
        if code != 0:
            return LiveStreams(
                available=False,
                room_id=rid,
                message=str(data.get("message") or f"获取直播流失败（code={code}）"),
            )
        payload = (data.get("data") or {}).get("playurl_info") or {}
        playurl = payload.get("playurl") or {}
        streams = playurl.get("stream") or []
        if not streams:
            return LiveStreams(available=False, room_id=rid, message="主播未开播或当前没有可用直播流")

        qn_names: dict[int, str] = {}
        for item in playurl.get("g_qn_desc") or []:
            try:
                qn_names[int(item.get("qn"))] = str(item.get("desc") or "")
            except (TypeError, ValueError):
                continue

        # (score, protocol, format, url, qn, codec)
        candidates: list[tuple[int, str, str, str, int, str]] = []
        for stream in streams:
            protocol = str(stream.get("protocol_name") or "")
            if protocol == "http_hls":
                p_rank = 0
            elif protocol == "http_stream":
                p_rank = 1
            else:
                p_rank = 3
            for fmt in stream.get("format") or []:
                format_name = str(fmt.get("format_name") or "")
                f_rank = 0 if format_name == "ts" else (1 if format_name == "fmp4" else (2 if format_name == "flv" else 3))
                for codec in fmt.get("codec") or []:
                    codec_name = str(codec.get("codec_name") or "")
                    if codec_name and codec_name not in self._LIVE_ALLOWED_CODECS:
                        continue
                    current_qn = _to_int(codec.get("current_qn"), 0)
                    for info in codec.get("url_info") or []:
                        host = str(info.get("host") or "")
                        base_url = str(codec.get("base_url") or "")
                        extra = str(info.get("extra") or "")
                        if not host or not base_url:
                            continue
                        if base_url.endswith("?"):
                            url = host + base_url + extra
                        elif "?" in base_url:
                            url = host + base_url + ("&" + extra if extra else "")
                        else:
                            url = host + base_url + ("?" + extra if extra else "")
                        # 同协议/格式内，优先更接近请求的 qn
                        qn_penalty = abs((current_qn or 10000) - int(qn)) // 100
                        candidates.append((p_rank * 100 + f_rank * 10 + qn_penalty, protocol, format_name, url, current_qn, codec_name))
                    break
        if not candidates:
            return LiveStreams(
                available=False, room_id=rid, message="没有找到 H.264 直播流，请尝试在浏览器打开"
            )

        play_best = min(candidates, key=lambda item: item[0])

        def record_rank(item: tuple[int, str, str, str, int, str]) -> tuple[int, int]:
            _score, protocol, fmt, *_ = item
            proto_rank = 0 if (protocol == "http_stream" and fmt == "flv") else (1 if protocol == "http_stream" else (2 if protocol == "http_hls" else 3))
            return proto_rank, -_score

        record_best = min(candidates, key=record_rank)
        return LiveStreams(
            available=True,
            room_id=rid,
            play_url=play_best[3],
            play_protocol=play_best[1],
            play_format=play_best[2],
            record_url=record_best[3],
            record_protocol=record_best[1],
            record_format=record_best[2],
            qn=play_best[4],
            qn_desc=qn_names.get(play_best[4], ""),
        )

    def get_live_play_info(self, room_id: int, qn: int = 10000) -> LivePlayInfo:
        """获取直播间播放地址（HLS / FLV），失败时返回 available=False。"""
        rid = int(room_id)
        streams = self.get_live_streams(rid, qn=qn)
        if not streams.available:
            return LivePlayInfo(available=False, room_id=rid, message=streams.message)
        return LivePlayInfo(
            available=True,
            room_id=rid,
            url=streams.play_url,
            protocol=streams.play_protocol,
            format=streams.play_format,
            qn=streams.qn,
            qn_desc=streams.qn_desc,
        )

    def get_live_record_info(self, room_id: int, qn: int = 10000) -> LivePlayInfo:
        """获取适合 ffmpeg 录制（FLV 优先）的直播流地址。"""
        rid = int(room_id)
        streams = self.get_live_streams(rid, qn=qn)
        if not streams.available:
            return LivePlayInfo(available=False, room_id=rid, message=streams.message)
        return LivePlayInfo(
            available=True,
            room_id=rid,
            url=streams.record_url,
            protocol=streams.record_protocol,
            format=streams.record_format,
            qn=streams.qn,
            qn_desc=streams.qn_desc,
        )

    # ------------------------------------------------------------- 视频下载
    _BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")
    _AV_RE = re.compile(r"(?:^|[/?&])av(\d+)", re.IGNORECASE)

    def _resolve_redirect(self, url: str, hops: int = 4) -> str:
        """不自动跟随跳转，逐跳拿到 Location（用于 b23.tv 短链）。"""
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
                return None

        opener = urllib.request.build_opener(_NoRedirect)
        current = url
        for _ in range(max(1, hops)):
            request = urllib.request.Request(
                current,
                headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": "https://www.bilibili.com/"},
                method="GET",
            )
            try:
                with opener.open(request, timeout=max(6.0, self.timeout)) as response:
                    _ = response.read(1024)
                return current
            except urllib.error.HTTPError as exc:
                location = exc.headers.get("Location") if exc.headers else None
                if exc.code in (301, 302, 303, 307, 308) and location:
                    current = urllib.parse.urljoin(current, location)
                    continue
                return current
            except (urllib.error.URLError, TimeoutError):
                return current
        return current

    def parse_video_url(self, url: str) -> dict[str, Any]:
        """解析 B 站视频/合集链接或 BV 号。

        返回 ``{"kind": "video", "bvid": ...}`` 或 ``{"kind": "season", "mid": ..., "season_id": ...}``。
        """
        text = (url or "").strip()
        if not text:
            raise ValueError("请先输入 B 站视频链接或 BV 号")
        if self._BV_RE.fullmatch(text):
            return {"kind": "video", "bvid": text}
        av_match = re.fullmatch(r"av(\d+)", text, re.IGNORECASE)
        if av_match:
            return {"kind": "video", "aid": int(av_match.group(1))}
        if not re.match(r"^https?://", text, re.IGNORECASE):
            raise ValueError("链接需要以 http:// 或 https:// 开头，或直接填写 BV 号")
        parsed = urllib.parse.urlparse(text)
        host = (parsed.hostname or "").lower()
        if host in ("b23.tv", "bili2233.cn") or host.endswith(".b23.tv"):
            text = self._resolve_redirect(text)
            parsed = urllib.parse.urlparse(text)
            host = (parsed.hostname or "").lower()
        bv = self._BV_RE.search(text)
        if bv:
            return {"kind": "video", "bvid": bv.group(0)}
        av = self._AV_RE.search(parsed.path + "?" + parsed.query)
        if av:
            return {"kind": "video", "aid": int(av.group(1))}
        if "bilibili.com" in host:
            path = parsed.path or ""
            match = re.search(r"/(\d+)/lists/(\d+)", path)
            if match:
                return {"kind": "season", "mid": int(match.group(1)), "season_id": int(match.group(2))}
            match = re.search(r"/(\d+)/channel/collectiondetail", path)
            if match:
                sid = urllib.parse.parse_qs(parsed.query).get("sid", [""])[0]
                if sid.isdigit():
                    return {"kind": "season", "mid": int(match.group(1)), "season_id": int(sid)}
            if "collectiondetail" in path:
                q = urllib.parse.parse_qs(parsed.query)
                mid = (q.get("mid") or [""])[0]
                sid = (q.get("sid") or [""])[0]
                if mid.isdigit() and sid.isdigit():
                    return {"kind": "season", "mid": int(mid), "season_id": int(sid)}
        raise ValueError("没有识别到 BV 号或合集链接")

    @staticmethod
    def _cover_url(value: str) -> str:
        url = str(value or "").strip()
        if url.startswith("//"):
            url = "https:" + url
        if url.startswith("http://"):
            url = "https://" + url[7:]
        return url

    def get_video_info(self, bvid: str | None = None, aid: int | None = None) -> VideoInfo:
        """获取视频详情（标题、分P、所属合集）。"""
        params: dict[str, Any] = {"bvid": bvid} if bvid else {"aid": int(aid or 0)}
        data = self._json(
            f"{API_VIDEO_VIEW}?{urllib.parse.urlencode(params)}", referer="https://www.bilibili.com/"
        )
        code = _to_int(data.get("code"), -1)
        if code != 0:
            raise ApiError(str(data.get("message") or f"获取视频信息失败（code={code}）"), payload=data)
        payload = data.get("data") or {}
        pages: list[VideoPage] = []
        for idx, page in enumerate(payload.get("pages") or [], 1):
            try:
                cid = int(page.get("cid") or 0)
                page_index = int(page.get("page") or idx)
                duration = int(page.get("duration") or 0)
            except (TypeError, ValueError):
                continue
            if cid <= 0:
                continue
            pages.append(
                VideoPage(
                    index=page_index,
                    cid=cid,
                    title=str(page.get("part") or payload.get("title") or ""),
                    duration=duration,
                )
            )
        season: VideoSeason | None = None
        raw_season = payload.get("ugc_season")
        if isinstance(raw_season, dict) and raw_season:
            try:
                ep_count = int(raw_season.get("ep_count") or 0)
            except (TypeError, ValueError):
                ep_count = 0
            season = VideoSeason(
                season_id=_to_int(raw_season.get("id"), 0),
                mid=_to_int(raw_season.get("mid"), 0),
                title=str(raw_season.get("title") or ""),
                cover=self._cover_url(str(raw_season.get("cover") or "")),
                ep_count=ep_count,
            )
        owner = payload.get("owner") or {}
        cover = self._cover_url(str(payload.get("pic") or ""))
        if cover.startswith("http://"):
            cover = "https://" + cover[7:]
        return VideoInfo(
            bvid=str(payload.get("bvid") or bvid or ""),
            aid=_to_int(payload.get("aid"), 0),
            cid=_to_int(payload.get("cid"), 0),
            title=str(payload.get("title") or ""),
            cover=cover,
            duration=_to_int(payload.get("duration"), 0),
            desc=str(payload.get("desc") or ""),
            owner_mid=_to_int(owner.get("mid"), 0),
            owner_name=str(owner.get("name") or ""),
            pages=pages,
            season=season,
        )

    def get_video_streams(
        self, bvid: str | None = None, aid: int | None = None, cid: int = 0, qn: int = 127
    ) -> PlayStreams:
        """获取视频 DASH 流（视频 + 音频），失败时抛出 :class:`ApiError`。"""
        params: dict[str, Any] = {
            "cid": int(cid),
            "qn": int(qn),
            "fnval": 4048,
            "fnver": 0,
            "fourk": 1,
        }
        if bvid:
            params["bvid"] = bvid
        else:
            params["avid"] = int(aid or 0)
        data = self._json(
            f"{API_VIDEO_PLAYURL}?{urllib.parse.urlencode(params)}",
            referer="https://www.bilibili.com/",
        )
        code = _to_int(data.get("code"), -1)
        if code != 0:
            raise ApiError(str(data.get("message") or f"获取视频流失败（code={code}）"), payload=data)
        payload = data.get("data") or {}
        result = PlayStreams(
            quality=_to_int(payload.get("quality"), 0),
            accept_quality=[_to_int(x, 0) for x in (payload.get("accept_quality") or []) if _to_int(x, 0) > 0],
            accept_desc=[str(x) for x in (payload.get("accept_description") or [])],
        )
        dash = payload.get("dash") or {}
        for item in dash.get("video") or []:
            url = str(item.get("baseUrl") or item.get("base_url") or "")
            if not url:
                continue
            backup = [
                str(u)
                for u in (item.get("backupUrl") or item.get("backup_url") or [])
                if u
            ]
            result.videos.append(
                VideoStream(
                    id=_to_int(item.get("id"), 0),
                    url=url,
                    backup_urls=backup,
                    bandwidth=_to_int(item.get("bandwidth"), 0),
                    codecs=str(item.get("codecs") or ""),
                    width=_to_int(item.get("width"), 0),
                    height=_to_int(item.get("height"), 0),
                    mime_type=str(item.get("mimeType") or item.get("mime_type") or ""),
                )
            )
        for item in dash.get("audio") or []:
            url = str(item.get("baseUrl") or item.get("base_url") or "")
            if not url:
                continue
            backup = [
                str(u)
                for u in (item.get("backupUrl") or item.get("backup_url") or [])
                if u
            ]
            result.audios.append(
                AudioStream(
                    id=_to_int(item.get("id"), 0),
                    url=url,
                    backup_urls=backup,
                    bandwidth=_to_int(item.get("bandwidth"), 0),
                    codecs=str(item.get("codecs") or ""),
                    mime_type=str(item.get("mimeType") or item.get("mime_type") or ""),
                )
            )
        for item in payload.get("durl") or []:
            url = str(item.get("url") or "")
            if not url:
                continue
            result.durls.append(
                VideoStream(
                    id=result.quality,
                    url=url,
                    backup_urls=[str(u) for u in (item.get("backup_url") or []) if u],
                    size=_to_int(item.get("size"), 0),
                    bandwidth=0,
                )
            )
        if not result.videos and not result.durls:
            raise ApiError("该视频没有可下载的视频流（可能需要登录或大会员）", payload=data)
        return result

    def get_season_archives(self, mid: int, season_id: int, page_num: int = 1, page_size: int = 30) -> SeasonResult:
        """获取合集（season）的分页视频列表，无需 WBI 签名。"""
        params = {
            "mid": int(mid),
            "season_id": int(season_id),
            "sort_reverse": "false",
            "page_num": max(1, int(page_num)),
            "page_size": max(1, min(100, int(page_size))),
        }
        data = self._json(
            f"{API_SEASON_ARCHIVES}?{urllib.parse.urlencode(params)}",
            referer=f"https://space.bilibili.com/{int(mid)}/lists/{int(season_id)}",
        )
        code = _to_int(data.get("code"), -1)
        if code != 0:
            return SeasonResult(
                season_id=int(season_id), mid=int(mid), message=str(data.get("message") or f"获取合集失败（code={code}）")
            )
        payload = data.get("data") or {}
        meta = payload.get("meta") or {}
        page = payload.get("page") or {}
        archives: list[SeasonArchive] = []
        for index, item in enumerate(payload.get("archives") or [], 1):
            bvid = str(item.get("bvid") or "")
            if not bvid:
                continue
            archives.append(
                SeasonArchive(
                    bvid=bvid,
                    aid=_to_int(item.get("aid"), 0),
                    title=str(item.get("title") or ""),
                    cover=self._cover_url(str(item.get("pic") or item.get("cover") or "")),
                    duration=_to_int(item.get("duration"), 0),
                    pubdate=_to_int(item.get("pubdate"), 0),
                    index=(int(page_num) - 1) * int(page_size) + index,
                )
            )
        return SeasonResult(
            season_id=_to_int(meta.get("season_id"), int(season_id)),
            mid=_to_int(meta.get("mid"), int(mid)),
            title=str(meta.get("title") or meta.get("name") or ""),
            cover=self._cover_url(str(meta.get("cover") or "")),
            total=_to_int(meta.get("total"), _to_int(page.get("total"), len(archives))),
            archives=archives,
        )

    def get_all_season_archives(self, mid: int, season_id: int, page_limit: int = 30) -> SeasonResult:
        """分页拉取整个合集（最多 page_limit 页 × 30 条）。"""
        merged: SeasonResult | None = None
        for page in range(1, page_limit + 1):
            part = self.get_season_archives(mid, season_id, page_num=page, page_size=30)
            if not merged:
                merged = part
            else:
                merged.archives.extend(part.archives)
            if not part.archives or len(merged.archives) >= max(1, part.total) or len(part.archives) < 30:
                break
        return merged or SeasonResult(season_id=int(season_id), mid=int(mid), message="合集为空")

    # ------------------------------------------------------------- 扫码登录
    def qr_login_generate(self) -> tuple[str, str]:
        """申请扫码登录二维码，返回 ``(qrcode_key, 二维码内容 URL)``。"""
        data = self._json(API_QR_GENERATE, referer="https://www.bilibili.com/")
        code = _to_int(data.get("code"), -1)
        if code != 0:
            raise ApiError(str(data.get("message") or "获取登录二维码失败"), payload=data)
        payload = data.get("data") or {}
        key = str(payload.get("qrcode_key") or "")
        url = str(payload.get("url") or "")
        if not key or not url:
            raise ApiError("登录接口没有返回二维码", payload=data)
        return key, url

    def qr_login_poll(self, qrcode_key: str) -> QrLoginStatus:
        """轮询扫码状态；成功时把响应 Set-Cookie 拼成可直接发送弹幕的 Cookie。"""
        url = f"{API_QR_POLL}?qrcode_key={urllib.parse.quote(qrcode_key)}&source=main-feature"
        try:
            body, headers = self._open_with_headers(url, referer="https://www.bilibili.com/")
            data = self._decode_json(body)
        except BilibiliError as exc:
            return QrLoginStatus(state="network_error", message=str(exc), code=-1)
        top_code = _to_int(data.get("code"), -1)
        payload = data.get("data") or {}
        if top_code != 0 or not isinstance(payload, dict):
            return QrLoginStatus(
                state="network_error",
                message=str(data.get("message") or f"登录接口异常（code={top_code}）"),
                code=top_code,
            )
        code = _to_int(payload.get("code"), -1)
        message = str(payload.get("message") or data.get("message") or "")
        if code == 0:
            cookie = self._cookie_from_qr(headers, str(payload.get("url") or ""))
            if not cookie:
                return QrLoginStatus(
                    state="error", code=code, message="登录成功但未拿到 SESSDATA / bili_jct，请改用浏览器复制 Cookie"
                )
            return QrLoginStatus(
                state="success",
                code=code,
                message=message or "登录成功",
                cookie=cookie,
                refresh_token=str(payload.get("refresh_token") or ""),
            )
        if code == 86101:
            return QrLoginStatus(state="waiting", code=code, message=message or "等待扫码")
        if code == 86090:
            return QrLoginStatus(state="scanned", code=code, message=message or "已扫码，请在手机上确认")
        if code == 86038:
            return QrLoginStatus(state="expired", code=code, message=message or "二维码已过期")
        return QrLoginStatus(state="error", code=code, message=message or f"扫码登录失败（code={code}）")

    @staticmethod
    def _cookie_from_qr(headers: Any, redirect_url: str) -> str:
        values: dict[str, str] = {}
        wanted = ("SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid")
        try:
            raw_headers = headers.get_all("Set-Cookie") or []
        except AttributeError:
            raw_headers = []
        for raw in raw_headers:
            for part in str(raw).split(";"):
                part = part.strip()
                if "=" not in part:
                    continue
                name, value = part.split("=", 1)
                if name in wanted and value:
                    values[name] = value
        # 网页端成功回调地址的参数里同样带有登录 Cookie，作为 Set-Cookie 的兜底
        query = urllib.parse.urlparse(redirect_url).query
        for chunk in query.split("&"):
            if "=" not in chunk:
                continue
            name, value = chunk.split("=", 1)
            if name in wanted and name not in values and value:
                values[name] = value
        if not values.get("SESSDATA") or not values.get("bili_jct"):
            return ""
        ordered = [name for name in wanted if name in values]
        return "; ".join(f"{name}={values[name]}" for name in ordered)

    def get_guard_level(self, room_id: int) -> int:
        """0 普通用户，3 舰长，2 提督，1 总督；拿不到时按 0 处理。"""
        try:
            data = self._json(f"{API_USER_INFO}?room_id={int(room_id)}")
        except BilibiliError:
            return 0
        payload = data.get("data") or {}
        info = payload.get("info") or payload
        return _to_int(info.get("guard_level"), 0)

    def get_emoticons(self, room_id: int) -> list[EmoticonPackage]:
        """获取直播间表情包；每个表情带 ``perm`` 表示当前账号能否使用。"""
        data = self._json(
            f"{API_EMOTICONS}?platform=pc&room_id={int(room_id)}",
            referer=f"https://live.bilibili.com/{room_id}",
        )
        code = _to_int(data.get("code"), -1)
        if code != 0:
            raise ApiError(str(data.get("message") or "获取表情失败"), payload=data)
        payload = data.get("data") or {}

        packages: list[EmoticonPackage] = []
        for pkg in payload.get("data") or []:
            pkg_name = str(pkg.get("pkg_name") or "")
            pkg_type = _to_int(pkg.get("pkg_type"), 1)
            # web 端只有 pkg_type == 3 的表情会插进输入框，可和文字一起发；
            # 其他类型走 dm_type=1 直发，服务端不接受附加文字。
            combinable = pkg_type == 3
            items: list[Emoticon] = []
            for emo in pkg.get("emoticons") or []:
                unique = str(emo.get("emoticon_unique") or "")
                if not unique:
                    continue
                url = str(emo.get("url") or "")
                if url.startswith("//"):
                    url = "https:" + url
                perm = _to_int(emo.get("perm"), 0) == 1
                unlock = str(emo.get("unlock_show_text") or "")
                if not unlock and not perm:
                    gift = _to_int(emo.get("unlock_need_gift"), 0)
                    level = _to_int(emo.get("unlock_need_level"), 0)
                    unlock = f"需礼物 {gift}" if gift else (f"需等级 {level}" if level else "未解锁")
                items.append(
                    Emoticon(
                        unique=unique,
                        name=str(emo.get("emoji") or emo.get("descript") or unique),
                        emoji=str(emo.get("emoji") or ""),
                        url=url,
                        perm=perm,
                        pkg_name=pkg_name,
                        unlock_text=unlock,
                        is_dynamic=_to_int(emo.get("is_dynamic"), 0) == 1,
                        combinable=combinable,
                    )
                )
            packages.append(
                EmoticonPackage(
                    pkg_id=_to_int(pkg.get("pkg_id"), 0),
                    name=pkg_name,
                    perm=_to_int(pkg.get("pkg_perm"), 0) == 1,
                    emoticons=items,
                    pkg_type=pkg_type,
                )
            )
        return packages

    def get_room_history(self, room_id: int, limit: int = 60) -> list[HistoryDanmaku]:
        """拉取直播间最近弹幕；返回按时间正序的列表。"""
        data = self._json(
            f"{API_HISTORY}?roomid={int(room_id)}&room_type=0",
            referer=f"https://live.bilibili.com/{room_id}",
        )
        code = _to_int(data.get("code"), -1)
        if code != 0:
            raise ApiError(str(data.get("message") or "获取弹幕失败"), payload=data)
        payload = data.get("data") or {}
        entries: list[HistoryDanmaku] = []
        seen: set[tuple[str, str, str]] = set()
        for section, admin in (("room", False), ("admin", True)):
            for row in payload.get(section) or []:
                text = str(row.get("text") or "").strip()
                if not text:
                    continue
                uid = str(row.get("uid") or "")
                timeline = str(row.get("timeline") or "")
                key = (uid, text, timeline)
                if key in seen:
                    continue
                seen.add(key)
                entries.append(
                    HistoryDanmaku(
                        uid=uid,
                        nickname=str(row.get("nickname") or ""),
                        text=text,
                        timeline=timeline,
                        dm_type=_to_int(row.get("dm_type"), 0),
                        is_admin=admin or _to_int(row.get("isadmin"), 0) == 1,
                    )
                )
        entries.sort(key=lambda item: item.timeline)
        return entries[-max(1, int(limit)):]

    def download_bytes(self, url: str) -> bytes:
        """下载表情图片（走同一个 UA/Referer，避免 CDN 403）。"""
        return self._open(url, referer="https://live.bilibili.com/")

    def resolve_room(self, room_id: int) -> RoomInfo:
        """把短号/房间号统一成发送弹幕要用的真实房间号，并带出标题等信息。"""
        requested = int(room_id)
        info = RoomInfo(room_id=requested)
        try:
            init = self._json(f"{API_ROOM_INIT}?id={requested}").get("data") or {}
        except BilibiliError as exc:
            log.warning("解析房间号失败，按原样使用 %s：%s", requested, exc)
            return info

        real_id = _to_int(init.get("room_id"), requested)
        info.room_id = real_id
        info.short_id = _to_int(init.get("short_id"), 0)
        info.live_status = _to_int(init.get("live_status"), 0)

        try:
            detail = self._json(f"{API_ROOM_INFO}?room_id={real_id}").get("data") or {}
            info.title = str(detail.get("title") or "")
            info.area = str(detail.get("area_name") or "")
            info.online = _to_int(detail.get("online"), 0)
            info.live_status = _to_int(detail.get("live_status"), info.live_status)
        except BilibiliError as exc:
            log.debug("获取房间详情失败：%s", exc)

        try:
            anchor = (self._json(f"{API_ANCHOR_INFO}?roomid={real_id}").get("data") or {}).get("info") or {}
            info.anchor = str(anchor.get("uname") or "")
        except BilibiliError as exc:
            log.debug("获取主播信息失败：%s", exc)

        return info

    def send_danmaku(
        self,
        msg: str,
        room_id: int,
        color: int = 5566168,
        fontsize: int = 25,
        mode: int = POSITION_ROLLING,
        emoticon_unique: str = "",
        emoticon_text: str = "",
        emoticon_combinable: bool = False,
    ) -> SendResult:
        """发送一条弹幕（文字或直播间表情），任何失败都转成 :class:`SendResult`。

        网页端抓包结论：

        * 可拼接文字的表情（``pkg_type == 3``）：把触发词 ``[emoji]`` 当作普通文字发送，
          例如 ``[妙][哇] 333``，不带 ``dm_type``。
        * 不可拼接的表情：``msg`` 直接填 ``emoticon_unique``，带 ``dm_type=1`` 和
          ``emoticonOptions=[object Object]``，服务端不接受附加文字。
        """
        text = " ".join(str(msg).split())
        if emoticon_unique and emoticon_combinable:
            trigger = (emoticon_text or emoticon_unique).strip()
            if not (trigger.startswith("[") and trigger.endswith("]")):
                trigger = f"[{trigger}]"
            text = trigger + (f" {text}" if text else "")
        elif emoticon_unique:
            if text:
                return SendResult(False, -1, "该表情不支持拼接文字")
            text = emoticon_unique
        if not text:
            return SendResult(False, -1, "弹幕内容为空")
        if not self.csrf:
            return SendResult(False, -111, "Cookie 里缺少 bili_jct，无法发送", CODE_HINTS[-111])

        payload = {
            "bubble": "0",
            "msg": text,
            "color": str(int(color)),
            "mode": str(int(mode)),
            "fontsize": str(int(fontsize)),
            "rnd": str(int(time.time())),
            "roomid": str(int(room_id)),
            "csrf": self.csrf,
            "csrf_token": self.csrf,
            "data_extend": '{"trackid":"-99998"}',
            "web_location": "444.8",
        }
        if emoticon_unique and not emoticon_combinable:
            payload["dm_type"] = "1"
            payload["emoticonOptions"] = "[object Object]"
        body = urllib.parse.urlencode(payload).encode("utf-8")
        referer = f"https://live.bilibili.com/{room_id}"

        try:
            data = self._json(API_SEND, data=body, referer=referer)
        except ApiError as exc:
            error_payload = exc.payload if isinstance(exc.payload, dict) else {}
            code = _to_int(error_payload.get("code"), -1)
            message = str(error_payload.get("message") or error_payload.get("msg") or exc)
            return SendResult(False, code, message, CODE_HINTS.get(code, ""), error_payload)
        except NetworkError as exc:
            return SendResult(False, -1, f"网络错误：{exc}", "检查网络或代理后重试")

        code = _to_int(data.get("code"), -1)
        message = str(data.get("message") or data.get("msg") or "")
        if code == 0:
            return SendResult(True, 0, message or "发送成功", "", data)
        return SendResult(False, code, message or "未知错误", CODE_HINTS.get(code, ""), data)


def _maybe_json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
