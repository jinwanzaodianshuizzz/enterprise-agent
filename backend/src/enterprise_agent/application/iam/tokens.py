"""令牌的签发与校验（Phase 1.1 · ADR-0037 D4）。

**令牌是 HS256 的 JWT**（RFC 7519 三段式）—— 用标准库的 ``hmac`` /
``hashlib`` / ``base64`` / ``json`` 实现，**不引入第三方依赖**
（替代方案对比见 ADR-0037 D4）。

**载荷只放身份标识** —— ``iss`` / ``sub``（用户 id）/ ``tid``（租户 id）/
``iat`` / ``exp`` / ``jti``。**绝不放角色与权限** —— 角色会变（授权调整、
角色禁用），把角色烤进令牌意味着**令牌到期前无法收回权限**。权限判定属
Tool Executor（``CLAUDE.md`` §4 红线 7）。

**校验清单九条**（ADR-0037 D4）—— 少一条都是漏洞：

1. 令牌长度 ≤ 4096；
2. 恰好三段；
3. header / payload 均为合法 base64url + 合法 JSON **对象**；
4. ``alg`` **只接受 ``HS256``** —— 显式拒绝 ``none`` 与一切非对称算法
   （防「算法混淆」攻击）；
5. 签名匹配（``hmac.compare_digest``）；
6. ``iss`` 与配置的 issuer 一致；
7. ``sub`` / ``tid`` 是合法 UUID；``iat`` / ``exp`` 是整数；
8. ``exp`` 未过期（容忍 ≤ 30 秒时钟偏移）；
9. ``iat`` 不在未来（容忍 ≤ 30 秒）。

**失败一律是同一个错误** :class:`TokenValidationError` —— **不区分原因**
（签名错 / 过期 / alg 错，对调用方是同一件事）。区分原因会泄露信息，
也会让调用方写出「按原因分支」的脆弱代码。

**将来切换路径** —— 签发与校验**都收敛在本模块**；接入企业 IdP 时换成
非对称签名（JWKS）只需替换本模块实现，调用方不变。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

__all__ = [
    "MAX_TOKEN_LENGTH",
    "TokenClaims",
    "TokenIssuer",
    "TokenValidationError",
]

#: 令牌的最大长度 —— 超长输入直接拒绝（防超长串拖垮解析）。
MAX_TOKEN_LENGTH = 4096

#: 允许的时钟偏移（秒）—— 容忍轻微不同步，不容忍真正的过期。
_CLOCK_SKEW_SECONDS = 30

#: 签名算法 —— **只支持这一个**。
_ALGORITHM = "HS256"


class TokenValidationError(Exception):
    """令牌无效 —— **不区分原因**。

    **为什么不细分** —— 细分（过期 / 签名错 / alg 错）会泄露信息，
    也会诱导调用方写「按原因分支」的脆弱代码。对调用方来说，
    「这个令牌不能用」就是全部。
    """


@dataclass(frozen=True)
class TokenClaims:
    """令牌载荷的解析结果。

    :param user_id: 用户标识（``sub``）。
    :param tenant_id: 租户标识（``tid``）。
    :param issuer: 签发方（``iss``）。
    :param issued_at: 签发时刻（``iat``）。
    :param expires_at: 过期时刻（``exp``）。
    :param token_id: 令牌唯一标识（``jti``）—— 便于日志追踪。
    """

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    issuer: str
    issued_at: datetime
    expires_at: datetime
    token_id: str


def _b64url_encode(raw: bytes) -> str:
    """bytes → base64url（**无填充**）。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    """base64url → bytes；解码失败抛 ``ValueError``。"""
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _sign(message: bytes, secret: bytes) -> bytes:
    """HMAC-SHA256 签名。"""
    return hmac.new(secret, message, hashlib.sha256).digest()


class TokenIssuer:
    """令牌的签发与校验。

    :param secret: 签名密钥（**机密**）。
    :param issuer: ``iss`` 声明值。
    :param ttl_seconds: 令牌有效期（秒）。
    """

    def __init__(self, *, secret: str, issuer: str, ttl_seconds: int) -> None:
        """构造签发器。

        :param secret: 签名密钥；**不得为空**。
        :param issuer: ``iss`` 声明值。
        :param ttl_seconds: 有效期（秒）；必须为正。
        :raises ValueError: 密钥为空或有效期非正。
        """
        if not secret:
            raise ValueError("令牌签名密钥不得为空")
        if ttl_seconds <= 0:
            raise ValueError("令牌有效期必须为正整数")
        self._secret = secret.encode("utf-8")
        self._issuer = issuer
        self._ttl_seconds = ttl_seconds

    @property
    def ttl_seconds(self) -> int:
        """令牌有效期（秒）。"""
        return self._ttl_seconds

    def issue(self, *, user_id: uuid.UUID, tenant_id: uuid.UUID) -> str:
        """签发一枚令牌。

        :param user_id: 用户标识。
        :param tenant_id: 租户标识。
        :return: JWT 字符串。
        """
        issued_at = datetime.now(UTC)
        expires_at = issued_at + timedelta(seconds=self._ttl_seconds)
        header = {"alg": _ALGORITHM, "typ": "JWT"}
        payload = {
            "iss": self._issuer,
            "sub": str(user_id),
            "tid": str(tenant_id),
            "iat": int(issued_at.timestamp()),
            "exp": int(expires_at.timestamp()),
            "jti": uuid.uuid4().hex,
        }
        header_part = _b64url_encode(
            json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        payload_part = _b64url_encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        signing_input = f"{header_part}.{payload_part}".encode("ascii")
        signature = _b64url_encode(_sign(signing_input, self._secret))
        return f"{header_part}.{payload_part}.{signature}"

    def decode(self, token: str) -> TokenClaims:
        """校验并解析令牌。

        :param token: JWT 字符串。
        :return: 解析出的载荷。
        :raises TokenValidationError: 令牌无效（**不区分原因**）。
        """
        try:
            claims = self._decode(token)
        except TokenValidationError:
            raise
        except Exception as exc:
            # 任何解析异常都归一为「令牌无效」—— 失败原因不外泄。
            raise TokenValidationError("令牌无效") from exc
        return claims

    def _decode(self, token: str) -> TokenClaims:
        """校验九项清单（ADR-0037 D4）。"""
        # ① 长度上限
        if not token or len(token) > MAX_TOKEN_LENGTH:
            raise TokenValidationError("令牌无效")

        # ② 恰好三段
        parts = token.split(".")
        if len(parts) != 3:
            raise TokenValidationError("令牌无效")
        header_part, payload_part, signature_part = parts

        # ③ header / payload 是合法 base64url + 合法 JSON 对象
        header = self._load_object(header_part)
        payload = self._load_object(payload_part)

        # ④ alg 只接受 HS256 —— 显式拒绝 none 与一切非对称算法
        if header.get("alg") != _ALGORITHM:
            raise TokenValidationError("令牌无效")

        # ⑤ 签名匹配（恒定时间比较）
        signing_input = f"{header_part}.{payload_part}".encode("ascii")
        expected = _b64url_encode(_sign(signing_input, self._secret))
        if not hmac.compare_digest(expected, signature_part):
            raise TokenValidationError("令牌无效")

        # ⑥ iss 一致
        if payload.get("iss") != self._issuer:
            raise TokenValidationError("令牌无效")

        # ⑦ 字段类型
        user_id = self._parse_uuid(payload.get("sub"))
        tenant_id = self._parse_uuid(payload.get("tid"))
        issued_at = self._parse_timestamp(payload.get("iat"))
        expires_at = self._parse_timestamp(payload.get("exp"))
        token_id = payload.get("jti")
        if not isinstance(token_id, str) or not token_id:
            raise TokenValidationError("令牌无效")

        now = datetime.now(UTC)
        # ⑧ exp 未过期（容忍轻微时钟偏移）
        if expires_at + timedelta(seconds=_CLOCK_SKEW_SECONDS) <= now:
            raise TokenValidationError("令牌无效")
        # ⑨ iat 不在未来（容忍轻微时钟偏移）
        if issued_at - timedelta(seconds=_CLOCK_SKEW_SECONDS) > now:
            raise TokenValidationError("令牌无效")

        return TokenClaims(
            user_id=user_id,
            tenant_id=tenant_id,
            issuer=self._issuer,
            issued_at=issued_at,
            expires_at=expires_at,
            token_id=token_id,
        )

    @staticmethod
    def _load_object(part: str) -> dict[str, Any]:
        """base64url 段 → JSON 对象；任何不合法的形态都归一为「令牌无效」。"""
        try:
            raw = _b64url_decode(part)
        except (ValueError, TypeError) as exc:
            raise TokenValidationError("令牌无效") from exc
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise TokenValidationError("令牌无效") from exc
        if not isinstance(parsed, dict):
            raise TokenValidationError("令牌无效")
        return parsed

    @staticmethod
    def _parse_uuid(value: Any) -> uuid.UUID:
        """载荷里的 UUID 字段 → UUID；不合法即「令牌无效」。"""
        if not isinstance(value, str):
            raise TokenValidationError("令牌无效")
        try:
            return uuid.UUID(value)
        except (AttributeError, TypeError, ValueError) as exc:
            raise TokenValidationError("令牌无效") from exc

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime:
        """载荷里的时间戳字段 → 带时区 datetime；不合法即「令牌无效」。"""
        if isinstance(value, bool) or not isinstance(value, int):
            raise TokenValidationError("令牌无效")
        return datetime.fromtimestamp(value, tz=UTC)
