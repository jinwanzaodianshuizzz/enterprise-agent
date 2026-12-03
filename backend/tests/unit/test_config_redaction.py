"""脱敏契约的单元测试（Phase 0.5F-01 · EA-05F01-T01 · Issue #55）。

覆盖三条契约：

1. **凭据一律以 ``***`` 代替**；
2. **无法安全脱敏时返回安全占位符** —— 绝不抛裸异常、绝不回显原文；
3. **机密字段由类型决定** —— 类型为机密类型的字段自动受保护，
   无需任何登记（新增字段忘记登记 = 不可能泄露）。

只测**外部可观察行为**（返回值、异常形态），不测 pydantic 内部实现。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from pydantic import BaseModel, SecretStr, ValidationError, field_validator

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.redaction import (
    CREDENTIAL_KEYS,
    REDACTED_MASK,
    UNREDACTABLE,
    is_secret_field,
    redact_connection_url,
)
from enterprise_agent.infrastructure.redis import client as redis_client

pytestmark = [pytest.mark.unit, pytest.mark.security]


# --------------------------------------------------------------------------------------
# 契约一：凭据一律以 *** 代替
# --------------------------------------------------------------------------------------


def test_连接串口令被掩码() -> None:
    脱敏 = redact_connection_url("postgresql://tester:超长口令@127.0.0.1:5432/enterprise_agent")

    assert "超长口令" not in 脱敏
    assert REDACTED_MASK in 脱敏
    assert "127.0.0.1" in 脱敏
    assert "5432" in 脱敏
    assert "enterprise_agent" in 脱敏


def test_无凭据的连接串保持原样() -> None:
    assert redact_connection_url("redis://127.0.0.1:16379/0") == "redis://127.0.0.1:16379/0"


def test_口令中的百分号编码不会残留() -> None:
    """口令被 URL 编码后仍不得以任何形态出现。"""
    脱敏 = redact_connection_url("redis://:p%40ss%3Aword@127.0.0.1:16379/0")

    assert "p%40ss" not in 脱敏
    assert "p@ss" not in 脱敏
    assert REDACTED_MASK in 脱敏


def test_IPv6地址的脱敏保留方括号() -> None:
    脱敏 = redact_connection_url("redis://:绝密口令@[::1]:16379/0")

    assert "绝密口令" not in 脱敏
    assert "[::1]" in 脱敏
    assert ":16379" in 脱敏


def test_用户名同样不外泄() -> None:
    """用户名本身也是凭据 —— 不得出现在可打印形态里。"""
    脱敏 = redact_connection_url("redis://acluser:绝密口令@127.0.0.1:16379/0")

    assert "acluser" not in 脱敏
    assert "绝密口令" not in 脱敏


# --------------------------------------------------------------------------------------
# 契约二：无法安全脱敏时返回安全占位符
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "非法连接串",
    [
        "redis://:绝密口令@127.0.0.1:99999/0",
        "redis://:绝密口令@127.0.0.1:notaport/0",
    ],
)
def test_非法端口返回兜底串且不泄露口令(非法连接串: str) -> None:
    脱敏 = redact_connection_url(非法连接串)

    assert 脱敏 == UNREDACTABLE
    assert "绝密口令" not in 脱敏


def test_空串返回空串() -> None:
    assert redact_connection_url("") == ""
    assert redact_connection_url("   ") == ""


def test_不是连接串的输入不回显原文() -> None:
    """既无协议也无主机 —— 无从脱敏，此时**不回显原文**。

    原文完全可能长得像口令（「回显即等于没脱敏」）。
    """
    脱敏 = redact_connection_url("绝密口令")

    assert 脱敏 == UNREDACTABLE
    assert "绝密口令" not in 脱敏


def test_脱敏函数永不抛异常() -> None:
    """脱敏出口用于诊断 —— 任何输入都不能让它自己抛出裸异常。"""
    for 候选 in ("", "   ", "://", "redis://", "redis://:@", "not a url at all", "a" * 500):
        脱敏 = redact_connection_url(候选)
        assert isinstance(脱敏, str)


# --------------------------------------------------------------------------------------
# 契约三：机密字段由类型决定
# --------------------------------------------------------------------------------------


class _含机密字段的模型(BaseModel):
    """测试用模型 —— 模拟「新增了一个机密字段但忘了登记」的场景。"""

    普通字段: str = "普通"
    机密字段: SecretStr = SecretStr("机密值")
    可空机密字段: SecretStr | None = None


class _仅普通字段的模型(BaseModel):
    普通字段: str = "普通"


def test_机密字段由类型自动识别() -> None:
    """**未登记进任何清单**的机密字段同样被识别。"""
    assert is_secret_field("机密字段", _含机密字段的模型) is True
    assert is_secret_field("可空机密字段", _含机密字段的模型) is True
    assert is_secret_field("普通字段", _含机密字段的模型) is False


def test_补充清单可以覆盖类型判定() -> None:
    """类型不是机密、但内容仍需脱敏的字段 —— 由补充清单登记。"""
    assert is_secret_field("普通字段", _仅普通字段的模型) is False
    assert is_secret_field("普通字段", _仅普通字段的模型, extra_names=("普通字段",)) is True


def test_未知字段名不判为机密() -> None:
    assert is_secret_field("根本不存在的字段", _仅普通字段的模型) is False


def test_现有配置模型的机密字段判定与实际一致() -> None:
    assert is_secret_field("database_url", Settings) is True
    assert is_secret_field("redis_url", Settings) is True
    assert is_secret_field("log_level", Settings) is False


#: 各机密字段的**合法**取值样本 —— 用于断言「已配置」形态。
_机密字段样本: dict[str, str] = {
    "database_url": "postgresql://tester:绝密口令@127.0.0.1:5432/db",
    "redis_url": "redis://:绝密口令@127.0.0.1:6379/0",
}

#: 各机密字段的**非法**取值样本 —— 用于断言校验失败路径不回显明文。
_机密字段非法样本: dict[str, str] = {
    "database_url": "mysql://tester:绝密口令@127.0.0.1:3306/db",
    "redis_url": "http://tester:绝密口令@127.0.0.1:6379/0",
}


def _全部机密字段名() -> list[str]:
    """列出模型里**全部**机密字段（按类型判定，不靠任何清单）。"""
    return [
        字段名
        for 字段名 in Settings.model_fields
        if is_secret_field(字段名, Settings)
    ]


@pytest.mark.parametrize("字段名", _全部机密字段名())
def test_每个机密字段在可打印视图里都是掩码(字段名: str) -> None:
    """**逐个**机密字段断言 —— 漏掉一个就是一处泄露点。

    字段名从模型**自动枚举**得出 —— 新增机密字段无需在本测试登记：
    枚举是自动的，漏登记的字段不会被静默放过（只会因缺少样本而报错，
    那正是「新增字段忘了纳入守护」的信号）。
    """
    配置 = Settings(**cast(Any, {字段名: _机密字段样本[字段名]}))

    视图 = 配置.redacted()

    assert 视图[字段名] == REDACTED_MASK
    assert "绝密口令" not in str(视图)


@pytest.mark.parametrize("字段名", _全部机密字段名())
def test_每个机密字段未配置时保持None(字段名: str) -> None:
    """未配置 ≠ 已脱敏 —— 抹成同一个形态会丢掉「配没配」这条信息。"""
    视图 = Settings().redacted()

    assert 视图[字段名] is None


@pytest.mark.parametrize("字段名", _全部机密字段名())
def test_每个机密字段校验失败都不回显明文(字段名: str) -> None:
    """**逐个**机密字段的校验失败路径都不得回显输入值。

    异常文本 / 错误明细 / 序列化三种形态逐一断言 —— 日志实际记录的
    是后两者，只断言 ``str(exc)`` 会漏掉真正的泄露点。
    """
    with pytest.raises(ValidationError) as 异常:
        Settings(**cast(Any, {字段名: _机密字段非法样本[字段名]}))

    明文 = "绝密口令"
    assert 明文 not in str(异常.value)
    assert 明文 not in 异常.value.json()
    assert all(明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())


def test_凭据型键集合只有一份共享定义() -> None:
    """连接池掩码用的键集合必须与共享定义是**同一个对象**。

    两处各列一份 → 将来新增凭据型参数只改了一处 = 一处新的泄露点。

    经 ``__dict__`` 取值而非直接属性访问 —— 连接层**不**把该集合
    作为自己的公开 API 再导出一次（那等于又开了一个可被另立定义的口子）。
    """
    assert redis_client.__dict__["CREDENTIAL_KEYS"] is CREDENTIAL_KEYS


# --------------------------------------------------------------------------------------
# 可打印配置视图
# --------------------------------------------------------------------------------------


class _扩展配置(Settings):
    """模拟「新增了一个机密字段」—— 未登记进任何清单。"""

    新增机密字段: SecretStr | None = None

    @field_validator("新增机密字段")
    @classmethod
    def _拒绝坏值(cls, value: SecretStr | None) -> SecretStr | None:
        """让该字段**能**校验失败 —— 否则无从观察异常路径的脱敏。"""
        if value is not None and "坏值" in value.get_secret_value():
            raise ValueError("机密值非法")
        return value


def test_可打印视图里机密项为掩码() -> None:
    配置 = Settings(database_url="postgresql://tester:超长口令@127.0.0.1:5432/db")

    视图 = 配置.redacted()

    assert 视图["database_url"] == REDACTED_MASK
    assert "超长口令" not in str(视图)


def test_可打印视图保留非机密项() -> None:
    """非机密项**原样保留** —— 整份抹掉就没有诊断价值。"""
    配置 = Settings(log_level="DEBUG", port=9999)

    视图 = 配置.redacted()

    assert 视图["log_level"] == "DEBUG"
    assert 视图["port"] == 9999


def test_可打印视图区分未配置与已脱敏() -> None:
    """未配置的机密项保持 ``None`` —— 抹成掩码就丢了「配没配」这条信息。"""
    视图 = Settings().redacted()

    assert 视图["database_url"] is None
    assert 视图["redis_url"] is None


def test_未登记的新增机密字段同样被掩码() -> None:
    """类型驱动 —— 忘记登记也不可能泄露。"""
    配置 = _扩展配置(新增机密字段="明文机密值")

    视图 = 配置.redacted()

    assert 视图["新增机密字段"] == REDACTED_MASK
    assert "明文机密值" not in str(视图)


# --------------------------------------------------------------------------------------
# 校验异常的三种形态
# --------------------------------------------------------------------------------------


def test_校验异常的三种形态均不含明文() -> None:
    """异常**文本 / 错误明细 / 序列化**三种形态都不得含明文机密。"""
    with pytest.raises(ValidationError) as 异常:
        Settings(redis_url="redis://:绝密口令@127.0.0.1:6379/99")

    明文 = "绝密口令"
    assert 明文 not in str(异常.value)
    assert 明文 not in 异常.value.json()
    assert all(明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())


def test_未登记的新增机密字段在校验异常里也被脱敏() -> None:
    """新增的机密字段在校验失败时同样不得回显。"""
    with pytest.raises(ValidationError) as 异常:
        _扩展配置(新增机密字段="明文机密坏值")

    明文 = "明文机密坏值"
    assert 明文 not in str(异常.value)
    assert 明文 not in 异常.value.json()
    assert all(明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())
