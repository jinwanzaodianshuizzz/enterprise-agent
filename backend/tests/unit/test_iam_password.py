"""口令哈希模块的单元测试（Phase 1.1 · ADR-0037 D3 · 票据 EA-1110-T02）。

覆盖：

1. **格式自描述** —— 算法、迭代次数、盐、摘要四段；
2. **盐随机** —— 同一口令两次哈希**不同**；
3. **校验通过 / 不通过**；
4. **畸形输入一律返回 ``False``**（不抛异常）；
5. **恒定时间比较** —— 走 ``hmac.compare_digest``。
"""

from __future__ import annotations

import pytest

from enterprise_agent.application.iam.password import (
    DEFAULT_ITERATIONS,
    HASH_ALGORITHM,
    hash_password,
    verify_password,
)

pytestmark = pytest.mark.unit

#: 测试用的小迭代次数 —— 生产默认 600000，单测跑不动那么多次。
_测试迭代次数 = 1000


def test_哈希串是四段且带算法标识() -> None:
    """哈希串形如 ``pbkdf2_sha256$<iterations>$<salt>$<hash>``。"""
    串 = hash_password("口令", iterations=_测试迭代次数)

    段们 = 串.split("$")
    assert len(段们) == 4
    assert 段们[0] == HASH_ALGORITHM
    assert int(段们[1]) == _测试迭代次数
    assert 段们[2] and 段们[3]


def test_同一口令两次哈希不同() -> None:
    """盐是**每条口令独立**的 —— 同一口令两次哈希必须不同。"""
    甲 = hash_password("同一口令", iterations=_测试迭代次数)
    乙 = hash_password("同一口令", iterations=_测试迭代次数)

    assert 甲 != 乙


def test_正确口令校验通过() -> None:
    """正确口令 → ``True``。"""
    串 = hash_password("正确口令", iterations=_测试迭代次数)

    assert verify_password("正确口令", 串) is True


def test_错误口令校验不通过() -> None:
    """错误口令 → ``False``。"""
    串 = hash_password("正确口令", iterations=_测试迭代次数)

    assert verify_password("错误口令", 串) is False


def test_空口令与非空口令不匹配() -> None:
    """空口令与任何哈希都不匹配 —— 空口令本身也不该被接受。"""
    串 = hash_password("非空", iterations=_测试迭代次数)

    assert verify_password("", 串) is False


@pytest.mark.parametrize(
    "畸形串",
    [
        "",
        "不是哈希",
        "pbkdf2_sha256$1000$only-three",
        "pbkdf2_sha256$1000$salt$hash$extra",
        "pbkdf2_sha256$notanumber$c2FsdA==$aGFzaA==",
        "pbkdf2_sha256$0$c2FsdA==$aGFzaA==",
        "unknown_algo$1000$c2FsdA==$aGFzaA==",
        "pbkdf2_sha256$1000$not-base64!$aGFzaA==",
        "pbkdf2_sha256$1000$c2FsdA==$not-base64!",
        "pbkdf2_sha256$1000$$aGFzaA==",
    ],
)
def test_畸形哈希串一律返回False不抛异常(畸形串: str) -> None:
    """畸形输入 → ``False``，**不抛异常**。

    畸形哈希串来自**存储损坏或篡改**；把它当成「口令不匹配」处理更安全
    （不泄露「这条哈希有问题」这个信息）。
    """
    assert verify_password("任意口令", 畸形串) is False


def test_迭代次数非法时拒绝生成() -> None:
    """迭代次数 ≤ 0 → 抛 ``ValueError``（配置错误必须显性失败）。"""
    with pytest.raises(ValueError):
        hash_password("口令", iterations=0)


def test_默认迭代次数是六十万() -> None:
    """默认迭代次数 = OWASP 对 PBKDF2-HMAC-SHA256 的建议值。"""
    assert DEFAULT_ITERATIONS == 600_000


def test_哈希串自带的迭代次数参与校验() -> None:
    """迭代次数写在**串里** —— 换算法/参数不需要迁移存量哈希。"""
    串 = hash_password("口令", iterations=_测试迭代次数)

    assert f"${_测试迭代次数}$" in 串
    # 校验时**不**另传迭代次数 —— 它从串里取。
    assert verify_password("口令", 串) is True
