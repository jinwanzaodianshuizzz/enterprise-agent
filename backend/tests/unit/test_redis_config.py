"""Redis 进程级配置（``Settings``）的单元测试。

（Phase 0.5D-01 · EA-05D01-T01 · Issue #28）

覆盖：默认值、环境变量加载、连接串格式校验（启动期拒绝）、
口令不外泄、连接参数可配置、以及「生产环境不强制配置 Redis」这条
**有意的差别**（Redis 不是事实来源）。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from enterprise_agent.infrastructure.config.settings import Environment, Settings

#: 生产环境必需的令牌签名密钥（≥ 32 字符）——Phase 1.1 · ADR-0037 D5 的启动期护栏要求。
生产令牌密钥 = "k" * 40

pytestmark = pytest.mark.unit

#: 测试用连接串（**不是真实凭据**，仅用于配置解析与脱敏断言）。
测试连接串 = "redis://:超长口令@127.0.0.1:16379/0"


def test_默认未配置Redis() -> None:
    """未配置连接串 = 不启用 Redis（开发 / 单元测试无需 Redis 即可启动）。"""
    配置 = Settings()

    assert 配置.redis_url is None


def test_连接串可由环境变量提供(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_REDIS_URL`` 能提供连接串。"""
    monkeypatch.setenv("EA_REDIS_URL", 测试连接串)

    配置 = Settings()

    assert 配置.redis_url is not None
    assert 配置.redis_url.get_secret_value() == 测试连接串


def test_连接串空串视为未配置() -> None:
    """空串语义与其他配置项一致 —— 视为「未设置」。"""
    配置 = Settings(redis_url="")

    assert 配置.redis_url is None


def test_连接参数默认值() -> None:
    """四个连接参数有明确的默认值（Spec D2）。"""
    配置 = Settings()

    assert 配置.redis_max_connections == 10
    assert 配置.redis_socket_connect_timeout == 5.0
    assert 配置.redis_socket_timeout == 5.0
    assert 配置.redis_health_check_interval == 30


def test_连接参数可配置() -> None:
    """连接参数独立成项 —— 改超时不必改连接串。"""
    配置 = Settings(
        redis_max_connections=3,
        redis_socket_connect_timeout=1.5,
        redis_socket_timeout=2.5,
        redis_health_check_interval=0,
    )

    assert 配置.redis_max_connections == 3
    assert 配置.redis_socket_connect_timeout == 1.5
    assert 配置.redis_socket_timeout == 2.5
    assert 配置.redis_health_check_interval == 0


def test_口令不外泄() -> None:
    """连接串整体按机密承载 —— repr / JSON 序列化里都不出现明文口令。"""
    配置 = Settings(redis_url=测试连接串)

    assert "超长口令" not in repr(配置)
    assert "超长口令" not in 配置.model_dump_json()
    assert "**********" in 配置.model_dump_json()


def test_非法协议在启动期被拒绝() -> None:
    """非 redis / rediss 协议在启动阶段就被拒绝（配置错误不拖到运行期）。"""
    with pytest.raises(ValidationError):
        Settings(redis_url="http://127.0.0.1:6379/0")


def test_缺主机名在启动期被拒绝() -> None:
    """缺少主机名 → 启动阶段拒绝。"""
    with pytest.raises(ValidationError):
        Settings(redis_url="redis://:口令@/0")


def test_非法库号在启动期被拒绝() -> None:
    """库号越界（Redis 默认 16 库）→ 启动阶段拒绝。"""
    with pytest.raises(ValidationError):
        Settings(redis_url="redis://127.0.0.1:6379/16")


def test_非法端口在启动期被拒绝() -> None:
    """端口越界 → 启动阶段拒绝。"""
    with pytest.raises(ValidationError):
        Settings(redis_url="redis://127.0.0.1:99999/0")


def test_生产环境不强制配置Redis() -> None:
    """生产环境**不**要求 ``EA_REDIS_URL`` —— Redis 不是事实来源。

    这与数据库「生产必填」是**有意的差别**（基线 §13.4 / Spec D2）：
    强制必填只会制造「为了启动而配置一个用不上的依赖」的假仪式。
    """
    配置 = Settings(environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥, database_url="postgresql://u:p@h:5432/d")

    assert 配置.redis_url is None


def test_生产环境配置了非法Redis连接串同样被拒绝() -> None:
    """生产环境配置了 Redis 时，格式校验同样生效。"""
    with pytest.raises(ValidationError):
        Settings(
            environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
            database_url="postgresql://u:p@h:5432/d",
            redis_url="ftp://127.0.0.1:6379/0",
        )


def test_校验失败的错误文本不含口令() -> None:
    """校验失败时**不回显输入值** —— 明文口令不得随异常栈进日志。

    pydantic 默认把 ``input_value`` 写进错误文本；连接串整体按机密承载，
    因此必须由 ``hide_input_in_errors`` 关掉（``CLAUDE.md`` §4 红线 11 / 14）。
    """
    with pytest.raises(ValidationError) as 异常:
        Settings(redis_url="redis://:绝密口令@127.0.0.1:6379/99")

    assert "绝密口令" not in str(异常.value)


def test_校验失败的结构化错误不含口令() -> None:
    """``errors()`` / ``json()`` 里同样**不含明文连接串**。

    ``hide_input_in_errors=True`` **只影响 ``str(异常)``** —— 这两个形态
    仍带原始 ``input``，而异常处理器与日志记录的恰恰是它们
    （``application/api/errors.py`` 的 ``logger.debug(exc.errors())``）。
    因此必须由 :func:`sanitize_validation_error` 统一改写。
    """
    with pytest.raises(ValidationError) as 异常:
        Settings(redis_url="redis://:绝密口令@127.0.0.1:6379/99")

    明文 = "绝密口令"
    assert 明文 not in str(异常.value)
    assert 明文 not in 异常.value.json()
    assert all(明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())


def test_脱敏后的错误仍保留定位信息() -> None:
    """脱敏**不牺牲诊断价值** —— 字段定位与错误说明仍在。"""
    with pytest.raises(ValidationError) as 异常:
        Settings(redis_url="redis://:绝密口令@127.0.0.1:6379/99")

    错误列表 = 异常.value.errors()
    assert len(错误列表) == 1
    assert 错误列表[0]["loc"] == ("redis_url",)
    assert "库号" in 错误列表[0]["msg"]


def test_非机密字段的输入值不被脱敏() -> None:
    """非机密字段的越界值仍是有效诊断信息 —— 不做过度脱敏。"""
    with pytest.raises(ValidationError) as 异常:
        Settings(redis_max_connections=0)

    错误列表 = 异常.value.errors()
    assert len(错误列表) == 1
    assert 错误列表[0]["loc"] == ("redis_max_connections",)
    assert 错误列表[0]["input"] == 0


def test_脱敏不丢失非机密字段的上下文() -> None:
    """非机密字段的 ``ctx``（阈值等）**不因脱敏而丢失**。

    重建错误时若把全部错误都压成自定义错误类型，``ctx`` 会一起消失 ——
    那会让「输入应 ≥ 1」这类阈值信息不可查，诊断价值受损。
    """
    with pytest.raises(ValidationError) as 异常:
        Settings(redis_max_connections=0)

    错误 = 异常.value.errors()[0]
    assert 错误["type"] == "greater_than_equal"
    assert 错误.get("ctx") == {"ge": 1}
