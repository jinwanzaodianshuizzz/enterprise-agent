"""进程级配置（``Settings``）的单元测试。

覆盖：默认值、环境变量加载、来源列表解析、按环境的派生策略、生产环境约束、
数据库连接配置（ADR-0022）。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from enterprise_agent.infrastructure.config.settings import Environment, Settings

pytestmark = pytest.mark.unit

#: 测试用连接串（**不是真实凭据**，仅用于配置解析与脱敏断言）。
测试连接串 = "postgresql://tester:超长口令@127.0.0.1:15432/test_db"


def test_默认值来自内置默认() -> None:
    """不提供任何配置时，全部取默认值。"""
    配置 = Settings()

    assert 配置.environment is Environment.DEVELOPMENT
    assert 配置.port == 8000
    assert 配置.api_prefix == "/api/v1"
    assert 配置.health_prefix == "/health"
    assert 配置.log_level == "INFO"


def test_环境变量可覆盖配置(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_*`` 环境变量能覆盖默认值。"""
    monkeypatch.setenv("EA_LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("EA_PORT", "9001")
    monkeypatch.setenv("EA_ENVIRONMENT", "testing")

    配置 = Settings()

    assert 配置.log_level == "DEBUG"
    assert 配置.port == 9001
    assert 配置.environment is Environment.TESTING


def test_构造参数优先于环境变量(monkeypatch: pytest.MonkeyPatch) -> None:
    """显式构造的参数优先级最高 —— 测试据此拿到确定性配置。"""
    monkeypatch.setenv("EA_PORT", "9001")

    配置 = Settings(port=1234)

    assert 配置.port == 1234


def test_来源列表支持逗号分隔(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_CORS_ORIGINS`` 用逗号分隔时能解析成列表。"""
    monkeypatch.setenv("EA_CORS_ORIGINS", "http://a.example, http://b.example")

    配置 = Settings()

    assert 配置.cors_origins == ["http://a.example", "http://b.example"]


def test_来源列表支持JSON数组(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_CORS_ORIGINS`` 用 JSON 数组时同样能解析。"""
    monkeypatch.setenv("EA_CORS_ORIGINS", '["http://a.example"]')

    配置 = Settings()

    assert 配置.cors_origins == ["http://a.example"]


def test_不加载env文件() -> None:
    """配置模型**明确关闭** ``.env`` 加载（ADR-0020 D6）。"""
    assert Settings.model_config.get("env_file") is None


def test_空字符串环境变量视为未设置(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_LOG_JSON=`` / ``EA_PORT=`` 这类空串不能把进程卡在启动阶段。

    回归测试：空串曾触发 pydantic 的 ``bool_parsing`` / ``int_parsing``
    校验失败，``Settings()`` 直接抛 ``ValidationError``，进程起不来 ——
    与 ``.env.example``「留空则由环境自动决定」的说明矛盾。
    """
    monkeypatch.setenv("EA_LOG_JSON", "")
    monkeypatch.setenv("EA_ENABLE_OPENAPI_DOCS", "")
    monkeypatch.setenv("EA_PORT", "")
    monkeypatch.setenv("EA_CORS_ALLOW_CREDENTIALS", "")

    配置 = Settings()

    assert 配置.log_json is None
    assert 配置.enable_openapi_docs is None
    assert 配置.port == 8000
    assert 配置.cors_allow_credentials is True


def test_空字符串来源白名单回落到默认值(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_CORS_ORIGINS=`` 视为「未设置」，回落到默认白名单。"""
    monkeypatch.setenv("EA_CORS_ORIGINS", "")

    配置 = Settings()

    assert 配置.cors_origins == ["http://localhost:5173"]


def test_生产环境默认关闭文档与错误细节() -> None:
    """生产环境：OpenAPI 关闭、JSON 日志开启、错误细节不外泄。"""
    配置 = Settings(environment=Environment.PRODUCTION, database_url=测试连接串)

    assert 配置.openapi_docs_enabled is False
    assert 配置.use_json_logging is True
    assert 配置.include_error_details is False


def test_开发环境默认开启文档() -> None:
    """非生产环境默认开放 OpenAPI 文档。"""
    配置 = Settings(environment=Environment.DEVELOPMENT)

    assert 配置.openapi_docs_enabled is True
    assert 配置.use_json_logging is False


def test_生产环境拒绝通配来源加凭据() -> None:
    """生产环境禁止「``*`` + 携带凭据」组合（ADR-0020 D7）。"""
    with pytest.raises(ValidationError):
        Settings(
                environment=Environment.PRODUCTION,
            cors_origins=["*"],
            cors_allow_credentials=True,
        )


def test_生产环境允许通配来源但关闭凭据() -> None:
    """关闭凭据后，「``*`` + 生产」是允许的。"""
    配置 = Settings(
        environment=Environment.PRODUCTION,
        cors_origins=["*"],
        cors_allow_credentials=False,
        database_url=测试连接串,
    )

    assert 配置.cors_origins == ["*"]


# --------------------------------------------------------------------------------------
# 数据库连接配置（ADR-0022）
# --------------------------------------------------------------------------------------


def test_数据库连接串默认未配置() -> None:
    """未配置连接串 = 不启用数据库（开发 / 单元测试无需数据库即可启动）。"""
    配置 = Settings()

    assert 配置.database_url is None


def test_数据库连接串可由环境变量提供(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_DATABASE_URL`` 能提供连接串。"""
    monkeypatch.setenv("EA_DATABASE_URL", 测试连接串)

    配置 = Settings()

    assert 配置.database_url is not None
    assert 配置.database_url.get_secret_value() == 测试连接串


def test_数据库口令不外泄() -> None:
    """连接串整体按机密承载 —— repr / JSON 序列化里都不出现明文口令。"""
    配置 = Settings(database_url=测试连接串)

    assert "超长口令" not in repr(配置)
    assert "超长口令" not in 配置.model_dump_json()
    # 序列化结果是掩码，不是明文。
    assert "**********" in 配置.model_dump_json()


def test_数据库连接串拒绝非PostgreSQL方言() -> None:
    """非 PostgreSQL 方言在启动阶段就被拒绝（配置错误不拖到运行期）。"""
    with pytest.raises(ValidationError):
        Settings(database_url="mysql://tester:secret@127.0.0.1:3306/test_db")


def test_数据库连接串空串视为未配置() -> None:
    """空串语义与其他配置项一致 —— 视为「未设置」。"""
    配置 = Settings(database_url="")

    assert 配置.database_url is None


def test_生产环境必须配置数据库连接串() -> None:
    """生产环境缺连接串直接拒绝启动（ADR-0022 D2）。"""
    with pytest.raises(ValidationError):
        Settings(environment=Environment.PRODUCTION)


def test_连接池参数可配置() -> None:
    """连接池参数有默认值，也可由环境变量覆盖。"""
    默认 = Settings()
    assert 默认.database_pool_size == 5
    assert 默认.database_max_overflow == 10
    assert 默认.database_pool_timeout == 30.0
    assert 默认.database_pool_recycle == 1800
    assert 默认.database_connect_timeout == 10

    自定义 = Settings(
        database_pool_size=3,
        database_max_overflow=1,
        database_pool_timeout=7.5,
        database_pool_recycle=60,
        database_connect_timeout=2,
    )
    assert 自定义.database_pool_size == 3
    assert 自定义.database_max_overflow == 1
    assert 自定义.database_pool_timeout == 7.5
    assert 自定义.database_pool_recycle == 60
    assert 自定义.database_connect_timeout == 2


def test_env文件不被加载(tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """``.env`` 文件**不会**被读取（ADR-0020 D6 / ADR-0021 D3）。

    回归测试：即使工作目录里存在 ``.env`` 且设置了 ``EA_PORT``，
    ``Settings()`` 也必须只读环境变量，取到默认值。
    """
    env文件 = tmp_path / ".env"
    env文件.write_text("EA_PORT=9999\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    配置 = Settings()

    assert 配置.port == 8000
