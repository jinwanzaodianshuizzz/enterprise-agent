"""本地登录口令的哈希与校验（Phase 1.1 · ADR-0037 D3）。

**格式自描述** —— 哈希串把算法与参数**写在串里**：

```text
pbkdf2_sha256$<iterations>$<salt_b64>$<hash_b64>
```

**为什么这样设计** —— 校验器按**算法前缀分派**，将来换算法（argon2id /
bcrypt）只需加一个分支，**存量哈希不需要迁移**。若把算法固定在代码里，
换算法就意味着全量重算 —— 那次重算需要旧口令的明文，做不到。

**为什么用标准库 PBKDF2 而不是 argon2 / bcrypt** —— 后两者都要新增第三方
依赖（argon2-cffi 还带二进制 wheel）；本期只做「本地登录发令牌」这一件事，
收益不抵成本。PBKDF2-HMAC-SHA256 是 **FIPS 认可**、OWASP 认可的标准 KDF，
且由 Python 标准库提供 —— **不是自研算法**（ADR-0037 D3 的替代方案对比）。

**盐是每个口令独立的** —— 16 字节 ``os.urandom``；盐与哈希一起存，
校验时原样取出。

**比较用恒定时间函数** —— ``hmac.compare_digest``，避免时序侧信道
（按字节提前返回会泄露前缀匹配长度）。

**本模块不引入任何第三方依赖** —— 只用 ``hashlib`` / ``hmac`` / ``base64`` /
``secrets``。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

__all__ = [
    "DEFAULT_ITERATIONS",
    "HASH_ALGORITHM",
    "SALT_BYTES",
    "hash_password",
    "verify_password",
]

#: 当前使用的算法标识 —— **哈希串的第一段**。
HASH_ALGORITHM = "pbkdf2_sha256"

#: 盐的字节数 —— 16 字节（128 bit）远超「同一口令不同用户不撞车」所需。
SALT_BYTES = 16

#: 默认迭代次数 —— OWASP 对 PBKDF2-HMAC-SHA256 的建议值（600000）。
DEFAULT_ITERATIONS = 600_000

#: 派生密钥的字节数 —— 等于 SHA-256 的输出长度。
_DERIVED_KEY_BYTES = 32

#: 哈希串的分段数 —— 算法 + 参数 + 盐 + 摘要。
_SEGMENT_COUNT = 4


def _b64encode(raw: bytes) -> str:
    """字节 → 标准 base64 字符串。"""
    return base64.b64encode(raw).decode("ascii")


def _b64decode(text: str) -> bytes:
    """标准 base64 字符串 → 字节；解码失败抛 ``ValueError``。"""
    return base64.b64decode(text.encode("ascii"), validate=True)


def hash_password(password: str, *, iterations: int = DEFAULT_ITERATIONS) -> str:
    """算出口令哈希串。

    **不抛异常**（除非迭代次数非法）—— 调用方（种子脚本 / 注册端点）
    拿到的一定是可直接入库的串。

    :param password: 明文口令。
    :param iterations: PBKDF2 迭代次数；由配置项
        ``EA_AUTH_PASSWORD_HASH_ITERATIONS`` 控制。
    :return: 形如 ``pbkdf2_sha256$600000$<salt>$<hash>`` 的哈希串。
    :raises ValueError: 迭代次数小于 1。
    """
    if iterations < 1:
        raise ValueError("迭代次数必须为正整数")

    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations, _DERIVED_KEY_BYTES
    )
    return f"{HASH_ALGORITHM}${iterations}${_b64encode(salt)}${_b64encode(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    """校验口令是否与哈希串匹配。

    **对任何畸形输入都返回 ``False``** —— 不抛异常。畸形哈希串来自
    **存储损坏或篡改**；把它当成「口令不匹配」处理更安全（不泄露
    「这条哈希有问题」这个信息）。

    :param password: 待校验的明文口令。
    :param encoded: 库里存的哈希串。
    :return: 匹配返回 ``True``；否则（含格式非法）返回 ``False``。
    """
    segments = encoded.split("$")
    if len(segments) != _SEGMENT_COUNT:
        return False

    algorithm, iterations_text, salt_text, digest_text = segments
    if algorithm != HASH_ALGORITHM:
        # **未知算法一律拒绝** —— 不「猜」算法。
        return False

    try:
        iterations = int(iterations_text)
    except ValueError:
        return False
    if iterations < 1:
        return False

    try:
        salt = _b64decode(salt_text)
        expected = _b64decode(digest_text)
    except (ValueError, TypeError):
        return False

    if not salt or not expected:
        return False

    actual = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations, len(expected)
    )
    # **恒定时间比较** —— 避免时序侧信道。
    return hmac.compare_digest(actual, expected)
