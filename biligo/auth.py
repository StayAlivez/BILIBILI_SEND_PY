"""Cookie 认证状态机：本地格式检查 + 服务端 login/nav 验证。"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field

from .client import BilibiliClient, LoginStatus, cookie_warnings, parse_cookie

STATE_EMPTY = "empty"
STATE_MALFORMED = "malformed"
STATE_UNVERIFIED = "unverified"
STATE_CHECKING = "checking"
STATE_VALID = "valid"
STATE_EXPIRED = "expired"
STATE_NETWORK_ERROR = "network_error"

STATE_LABELS = {
    STATE_EMPTY: "未填写",
    STATE_MALFORMED: "格式不完整",
    STATE_UNVERIFIED: "未验证",
    STATE_CHECKING: "验证中…",
    STATE_VALID: "已登录",
    STATE_EXPIRED: "Cookie 已失效",
    STATE_NETWORK_ERROR: "验证失败",
}


def cookie_fingerprint(raw: str) -> str:
    return hashlib.sha256((raw or "").strip().encode("utf-8", "replace")).hexdigest()[:24]


@dataclass
class CookieState:
    state: str = STATE_EMPTY
    message: str = ""
    uid: str = ""
    uname: str = ""
    checked_at: float | None = None
    warnings: list[str] = field(default_factory=list)
    fingerprint: str = ""

    @property
    def label(self) -> str:
        return STATE_LABELS.get(self.state, self.state)

    @property
    def is_valid(self) -> bool:
        return self.state == STATE_VALID

    @property
    def is_expired(self) -> bool:
        return self.state in (STATE_EXPIRED, STATE_MALFORMED)

    @property
    def is_checking(self) -> bool:
        return self.state == STATE_CHECKING

    @property
    def has_cookie(self) -> bool:
        return self.state != STATE_EMPTY

    @property
    def detail(self) -> str:
        if self.state == STATE_VALID:
            who = self.uname or (f"UID {self.uid}" if self.uid else "已登录")
            if self.uname and self.uid:
                who = f"{self.uname}（UID {self.uid}）"
            return who
        return self.message or STATE_LABELS.get(self.state, "")

    @property
    def short_detail(self) -> str:
        if self.state == STATE_VALID:
            return self.uname or (f"UID {self.uid}" if self.uid else "已登录")
        return self.message or STATE_LABELS.get(self.state, "")

    @property
    def checked_text(self) -> str:
        if not self.checked_at:
            return ""
        return time.strftime("%H:%M:%S", time.localtime(self.checked_at))


def local_cookie_state(raw: str) -> CookieState:
    """不联网的快速检查：判断空、缺字段，以及本地能解析出的 UID。"""
    raw = (raw or "").strip()
    if not raw:
        return CookieState(state=STATE_EMPTY, message="尚未填写 Cookie")
    parsed = parse_cookie(raw)
    warnings = cookie_warnings(raw)
    uid = parsed.get("DedeUserID", "")
    fp = cookie_fingerprint(raw)
    if warnings:
        return CookieState(
            state=STATE_MALFORMED, message="；".join(warnings), uid=uid, warnings=warnings, fingerprint=fp
        )
    return CookieState(state=STATE_UNVERIFIED, message="尚未验证登录状态", uid=uid, fingerprint=fp)


def verify_cookie(raw: str, timeout: float = 8.0) -> CookieState:
    """调用 B 站 nav 接口验证 Cookie 是否真的可用。"""
    base = local_cookie_state(raw)
    if base.state in (STATE_EMPTY, STATE_MALFORMED):
        return base
    client = BilibiliClient(raw, timeout=timeout)
    status: LoginStatus = client.check_login()
    now = time.time()
    if not status.known:
        return CookieState(
            state=STATE_NETWORK_ERROR,
            message=status.message or "无法连接 B 站验证登录状态",
            uid=base.uid,
            checked_at=now,
            fingerprint=base.fingerprint,
        )
    if not status.logged_in:
        return CookieState(
            state=STATE_EXPIRED,
            message=status.message or "Cookie 已失效或未登录",
            uid=base.uid,
            checked_at=now,
            fingerprint=base.fingerprint,
        )
    return CookieState(
        state=STATE_VALID,
        message="登录状态有效",
        uid=status.uid or base.uid,
        uname=status.uname,
        checked_at=now,
        fingerprint=base.fingerprint,
    )
