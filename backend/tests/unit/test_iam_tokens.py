"""令牌模块的单元测试（Phase 1.1 · ADR-0037 D4 · 票据 EA-1110-T03）。

**逐条覆盖九项校验清单**（ADR-0037 D4）—— 少一条都是漏洞。
本文件是那份清单的**可执行副本**。
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest

from enterprise_agent.application.iam.tokens import (
    MAX_TOKEN_LENGTH,
    TokenIssuer,
    TokenValidationError,
)

pytestmark = pytest.mark.unit

#: 测试用密钥 —— 生产由 ``EA_AUTH_TOKEN_SECRET`` 提供（≥ 32 字符）。
_密钥 = "k" * 40
_签发方 = "enterprise-agent-test"


def _签发器(**覆盖: object) -> TokenIssuer:
    """造一个签发器。"""
    参数: dict[str, object] = {
        "secret": _密钥,
        "issuer": _签发方,
        "ttl_seconds": 3600,
    }
    参数.update(覆盖)
    return TokenIssuer(**参数)  # type: ignore[arg-type]


def _解段(段: str) -> dict[str, object]:
    """base64url 段 → JSON 字典（测试辅助）。"""
    padding = "=" * (-len(段) % 4)
    载荷 = json.loads(base64.urlsafe_b64decode(段 + padding).decode("utf-8"))
    assert isinstance(载荷, dict)
    return cast(dict[str, object], 载荷)


def _改段(令牌: str, 位置: int, 新载荷: dict[str, object]) -> str:
    """把令牌的某一段换成新的 JSON 载荷（保持签名不变）。"""
    段们 = 令牌.split(".")
    段们[位置] = (
        base64.urlsafe_b64encode(json.dumps(新载荷).encode("utf-8"))
        .rstrip(b"=")
        .decode("ascii")
    )
    return ".".join(段们)


def _造令牌(
    签发器: TokenIssuer,
    *,
    载荷覆盖: dict[str, object] | None = None,
) -> str:
    """造一枚令牌 —— 载荷可被覆盖（用于构造非法形态）。"""
    令牌 = 签发器.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    if 载荷覆盖 is None:
        return 令牌
    段们 = 令牌.split(".")
    载荷 = _解段(段们[1])
    载荷.update(载荷覆盖)
    return _改段(令牌, 1, 载荷)


# --------------------------------------------------------------------------------------
# 签发
# --------------------------------------------------------------------------------------


def test_签发的令牌是三段jwt() -> None:
    """令牌 = ``header.payload.signature`` 三段。"""
    令牌 = _签发器().issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())

    assert 令牌.count(".") == 2


def test_签发的载荷含六个字段且不含角色() -> None:
    """载荷 = ``iss`` / ``sub`` / ``tid`` / ``iat`` / ``exp`` / ``jti``。

    **不含角色与权限** —— 角色会变，烤进令牌意味着到期前无法收回权限。
    """
    用户 = uuid.uuid4()
    租户 = uuid.uuid4()
    令牌 = _签发器().issue(user_id=用户, tenant_id=租户)

    载荷 = _解段(令牌.split(".")[1])
    assert set(载荷) == {"iss", "sub", "tid", "iat", "exp", "jti"}
    assert 载荷["sub"] == str(用户)
    assert 载荷["tid"] == str(租户)
    assert 载荷["iss"] == _签发方


def test_签发的头部固定为HS256() -> None:
    """头部固定 ``{"alg": "HS256", "typ": "JWT"}``。"""
    令牌 = _签发器().issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())

    assert _解段(令牌.split(".")[0]) == {"alg": "HS256", "typ": "JWT"}


def test_签发器拒绝空密钥() -> None:
    """空密钥 → ``ValueError``（配置错误必须显性失败）。"""
    with pytest.raises(ValueError):
        TokenIssuer(secret="", issuer=_签发方, ttl_seconds=3600)


def test_签发器拒绝非正有效期() -> None:
    """有效期 ≤ 0 → ``ValueError``。"""
    with pytest.raises(ValueError):
        TokenIssuer(secret=_密钥, issuer=_签发方, ttl_seconds=0)


# --------------------------------------------------------------------------------------
# 校验清单（九项）
# --------------------------------------------------------------------------------------


def test_正常令牌解析成功() -> None:
    """正常令牌 → 解析出载荷。"""
    签发器 = _签发器()
    用户 = uuid.uuid4()
    租户 = uuid.uuid4()
    令牌 = 签发器.issue(user_id=用户, tenant_id=租户)

    载荷 = 签发器.decode(令牌)

    assert 载荷.user_id == 用户
    assert 载荷.tenant_id == 租户
    assert 载荷.issuer == _签发方
    assert 载荷.expires_at > 载荷.issued_at


def test_超长令牌被拒() -> None:
    """清单①：令牌长度 ≤ 4096。"""
    签发器 = _签发器()

    with pytest.raises(TokenValidationError):
        签发器.decode("a" * (MAX_TOKEN_LENGTH + 1))


@pytest.mark.parametrize("畸形", ["", "a.b", "a.b.c.d", "abc"])
def test_非三段令牌被拒(畸形: str) -> None:
    """清单②：恰好三段。"""
    with pytest.raises(TokenValidationError):
        _签发器().decode(畸形)


def test_非JSON段被拒() -> None:
    """清单③：header / payload 必须是合法 base64url + 合法 JSON 对象。"""
    签发器 = _签发器()
    令牌 = 签发器.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    段们 = 令牌.split(".")
    段们[1] = "!!!不是base64!!!"

    with pytest.raises(TokenValidationError):
        签发器.decode(".".join(段们))


def test_载荷不是JSON对象时被拒() -> None:
    """清单③：payload 必须是 **JSON 对象**，不是数组。"""
    签发器 = _签发器()
    令牌 = 签发器.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    段们 = 令牌.split(".")
    段们[1] = (
        base64.urlsafe_b64encode(b"[1,2,3]").rstrip(b"=").decode("ascii")
    )

    with pytest.raises(TokenValidationError):
        签发器.decode(".".join(段们))


def test_alg为none时被拒() -> None:
    """清单④：**显式拒绝** ``alg=none`` —— 防「无签名」伪造。"""
    签发器 = _签发器()
    令牌 = 签发器.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    段们 = 令牌.split(".")
    段们[0] = (
        base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode())
        .rstrip(b"=")
        .decode("ascii")
    )

    with pytest.raises(TokenValidationError):
        签发器.decode(".".join(段们))


def test_非HS256算法被拒() -> None:
    """清单④：一切非对称算法同样被拒（防「算法混淆」攻击）。"""
    签发器 = _签发器()
    令牌 = 签发器.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    段们 = 令牌.split(".")
    段们[0] = (
        base64.urlsafe_b64encode(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        .rstrip(b"=")
        .decode("ascii")
    )

    with pytest.raises(TokenValidationError):
        签发器.decode(".".join(段们))


def test_签名被篡改时被拒() -> None:
    """清单⑤：签名必须匹配。"""
    签发器 = _签发器()
    令牌 = 签发器.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    段们 = 令牌.split(".")
    段们[2] = "A" * len(段们[2])

    with pytest.raises(TokenValidationError):
        签发器.decode(".".join(段们))


def test_另一个密钥签发的令牌被拒() -> None:
    """清单⑤：密钥不同 → 签名不匹配。"""
    甲 = _签发器()
    乙 = _签发器(secret="x" * 40)
    令牌 = 乙.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())

    with pytest.raises(TokenValidationError):
        甲.decode(令牌)


def test_签发方不匹配时被拒() -> None:
    """清单⑥：``iss`` 必须与配置一致。"""
    甲 = _签发器()
    乙 = _签发器(issuer="另一个签发方")
    令牌 = 乙.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())

    with pytest.raises(TokenValidationError):
        甲.decode(令牌)


def test_载荷字段类型不对时被拒() -> None:
    """清单⑦：``sub`` / ``tid`` 必须是合法 UUID；``iat`` / ``exp`` 必须是整数。"""
    签发器 = _签发器()
    令牌 = 签发器.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())

    with pytest.raises(TokenValidationError):
        签发器.decode(_改段(令牌, 1, {"sub": "不是UUID"}))

    with pytest.raises(TokenValidationError):
        签发器.decode(_改段(令牌, 1, {"tid": "不是UUID"}))

    with pytest.raises(TokenValidationError):
        签发器.decode(_改段(令牌, 1, {"exp": "不是整数"}))

    with pytest.raises(TokenValidationError):
        签发器.decode(_改段(令牌, 1, {"jti": ""}))


def test_过期令牌被拒() -> None:
    """清单⑧：``exp`` 未过期。"""
    签发器 = _签发器()
    令牌 = 签发器.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    过期时刻 = int((datetime.now(UTC) - timedelta(hours=1)).timestamp())

    with pytest.raises(TokenValidationError):
        签发器.decode(_改段(令牌, 1, {"exp": 过期时刻}))


def test_未来签发的令牌被拒() -> None:
    """清单⑨：``iat`` 不在未来。"""
    签发器 = _签发器()
    令牌 = 签发器.issue(user_id=uuid.uuid4(), tenant_id=uuid.uuid4())
    未来时刻 = int((datetime.now(UTC) + timedelta(hours=1)).timestamp())

    with pytest.raises(TokenValidationError):
        签发器.decode(_改段(令牌, 1, {"iat": 未来时刻}))


def test_失败不区分原因() -> None:
    """**所有失败都是同一个异常类型** —— 不泄露「哪里错了」。"""
    签发器 = _签发器()

    for 令牌 in ("", "a.b", "a.b.c"):
        with pytest.raises(TokenValidationError):
            签发器.decode(令牌)
