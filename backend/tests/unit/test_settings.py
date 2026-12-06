"""进程级配置（``Settings``）的单元测试。

覆盖：默认值、环境变量加载、来源列表解析、按环境的派生策略、生产环境约束、
数据库连接配置（ADR-0022），以及 Phase 0.5F-01 新增的：

* **校验错误可定位与多错聚合**（EA-05F01-T02 · Issue #56）；
* **环境隔离矩阵与两条启动期护栏**（EA-05F01-T03 · Issue #57）。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from enterprise_agent.infrastructure.config.settings import Environment, Settings

#: 生产环境必需的令牌签名密钥（≥ 32 字符）——Phase 1.1 · ADR-0037 D5 的启动期护栏要求。
生产令牌密钥 = "k" * 40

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


def test_健康检查配置项取默认值() -> None:
    """健康检查的两个配置项有**明确的默认值**（规格 §6.1）。

    默认值直接决定「探测多久算超时」「结果缓存多久」——
    没有默认值就等于每次判定都要人肉传参。
    """
    配置 = Settings()

    assert 配置.health_probe_timeout_seconds == 2.0
    assert 配置.health_probe_cache_ttl_seconds == 5.0


def test_健康检查配置项可由环境变量覆盖(monkeypatch: pytest.MonkeyPatch) -> None:
    """两个配置项都能由 ``EA_*`` 环境变量覆盖。"""
    monkeypatch.setenv("EA_HEALTH_PROBE_TIMEOUT_SECONDS", "3.5")
    monkeypatch.setenv("EA_HEALTH_PROBE_CACHE_TTL_SECONDS", "0")

    配置 = Settings()

    assert 配置.health_probe_timeout_seconds == 3.5
    assert 配置.health_probe_cache_ttl_seconds == 0.0


def test_健康检查配置项留空视为未设置(monkeypatch: pytest.MonkeyPatch) -> None:
    """留空 = 未设置 = 取默认值 —— 与全局「任何变量留空 = 未设置」一致。"""
    monkeypatch.setenv("EA_HEALTH_PROBE_TIMEOUT_SECONDS", "")
    monkeypatch.setenv("EA_HEALTH_PROBE_CACHE_TTL_SECONDS", "")

    配置 = Settings()

    assert 配置.health_probe_timeout_seconds == 2.0
    assert 配置.health_probe_cache_ttl_seconds == 5.0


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
    配置 = Settings(
        environment=Environment.PRODUCTION,
        auth_token_secret=生产令牌密钥,
        database_url=测试连接串,
    )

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
                environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
            cors_origins=["*"],
            cors_allow_credentials=True,
        )


def test_生产环境允许通配来源但关闭凭据() -> None:
    """关闭凭据后，「``*`` + 生产」是允许的。"""
    配置 = Settings(
        environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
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


def test_数据库连接串格式合法时通过() -> None:
    """合法连接串正常构造。"""
    配置 = Settings(database_url="postgresql://tester:pw@127.0.0.1:5432/test_db")

    assert 配置.database_url is not None


@pytest.mark.parametrize(
    ("连接串", "关键词"),
    [
        ("postgresql://tester:pw@/test_db", "主机名"),
        ("postgresql://tester:pw@127.0.0.1:5432/", "库名"),
        ("postgresql://tester:pw@127.0.0.1:不是端口/test_db", "端口"),
        ("postgresql://tester:pw@127.0.0.1:99999/test_db", "端口"),
        ("postgresql://tester:pw@127.0.0.1:0/test_db", "端口"),
    ],
)
def test_数据库连接串格式非法时拒绝启动(连接串: str, 关键词: str) -> None:
    """**格式五项**（方言 / scheme / host / port / db）缺一即拒绝（规格 D8）。

    错误消息必须**点名变量**并说明**缺了什么** —— 运维据此直接改连接串。
    """
    with pytest.raises(ValidationError) as 异常:
        Settings(database_url=连接串)

    文本 = str(异常.value)
    assert "EA_DATABASE_URL" in 文本
    assert 关键词 in 文本


def test_生产环境必须配置数据库连接串() -> None:
    """生产环境缺连接串直接拒绝启动（ADR-0022 D2）。"""
    with pytest.raises(ValidationError):
        Settings(environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥)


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


# --------------------------------------------------------------------------------------
# 校验错误可定位与多错聚合
# （Phase 0.5F-01 · EA-05F01-T02 · Issue #56）
# --------------------------------------------------------------------------------------


def test_生产缺数据库连接串的错误点名变量名() -> None:
    """错误消息必须点名**是哪个变量** —— 不用翻源码定位（规格 D8）。"""
    with pytest.raises(ValidationError) as 异常:
        Settings(environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥)

    文本 = str(异常.value)
    assert "EA_DATABASE_URL" in 文本
    assert "生产环境" in 文本


@pytest.mark.parametrize("环境", [Environment.DEVELOPMENT, Environment.TESTING])
def test_非生产环境缺数据库连接串不报错(环境: Environment) -> None:
    """「没配」与「配错了」是两件事 —— 前者不是错误（规格 D8）。"""
    配置 = Settings(environment=环境)

    assert 配置.database_url is None


@pytest.mark.parametrize(
    ("参数", "变量名"),
    [
        ({"database_url": "mysql://tester:pw@127.0.0.1:3306/db"}, "EA_DATABASE_URL"),
        ({"redis_url": "http://tester:pw@127.0.0.1:6379/0"}, "EA_REDIS_URL"),
        ({"port": "不是数字"}, "EA_PORT"),
        ({"cors_origins": "[不是 JSON"}, "EA_CORS_ORIGINS"),
        ({"redis_max_connections": 0}, "EA_REDIS_MAX_CONNECTIONS"),
    ],
)
def test_非法配置值的错误可定位(参数: dict[str, Any], 变量名: str) -> None:
    """每一类非法配置都必须给出**变量名 + 原因**。"""
    with pytest.raises(ValidationError) as 异常:
        Settings(**参数)

    assert 变量名 in str(异常.value)


def test_生产CORS禁令的错误点名两个变量() -> None:
    """生产环境禁止「通配来源 + 携带凭据」（ADR-0020 D7）。"""
    with pytest.raises(ValidationError) as 异常:
        Settings(
            environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
            cors_origins=["*"],
            cors_allow_credentials=True,
        )

    文本 = str(异常.value)
    assert "EA_CORS_ORIGINS" in 文本
    assert "EA_CORS_ALLOW_CREDENTIALS" in 文本


def test_多个字段级错误一次性报出() -> None:
    """字段级错误由 pydantic 自动聚合 —— 一次改一个启一次的试错不该发生。"""
    with pytest.raises(ValidationError) as 异常:
        Settings(port="不是数字", redis_max_connections=0)

    明细 = 异常.value.errors()
    assert len(明细) == 2
    assert {错误["loc"][0] for 错误 in 明细} == {"port", "redis_max_connections"}


def test_字段级错误与模型级错误共存不互吞() -> None:
    """**模型级规则失败时字段级错误不得被吞掉**（规格 D8 / 验收项 A11）。

    pydantic 的模型级校验器只在字段全部合法后才运行 —— 字段一旦出错，
    模型级规则**根本没被执行**。本用例钉住聚合行为：两类错误一次性报出。
    """
    with pytest.raises(ValidationError) as 异常:
        Settings(environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥, redis_url="http://tester:pw@h:6379/0")

    明细 = 异常.value.errors()
    字段级 = [错误 for 错误 in 明细 if 错误["loc"]]
    模型级 = [错误 for 错误 in 明细 if not 错误["loc"]]

    assert len(字段级) == 1
    assert len(模型级) == 1
    assert 字段级[0]["loc"] == ("redis_url",)
    assert "EA_DATABASE_URL" in 模型级[0]["msg"]


def test_非机密字段的诊断上下文原样保留() -> None:
    """脱敏不得吞掉诊断信息 —— 阈值 ``ctx`` 必须原样保留（规格 D6(3)）。"""
    with pytest.raises(ValidationError) as 异常:
        Settings(redis_max_connections=0)

    错误 = 异常.value.errors()[0]
    assert 错误["ctx"]["ge"] == 1
    assert 错误["input"] == 0


def test_可选配置缺失不报错但配错必报错() -> None:
    """「没配」不报错；「配错了」必须报错（规格 D8 / 验收项 A12）。"""
    assert Settings().redis_url is None

    with pytest.raises(ValidationError):
        Settings(redis_url="http://tester:pw@127.0.0.1:6379/0")


def test_非法配置在导入期即失败进程起不来() -> None:
    """**构造期即失败** —— 进程起不来，而不是「起得来但一查就炸」。

    用**子进程**验证：ASGI 加载目标在**导入期**构造配置，配置非法时
    导入直接失败，进程以非零码退出（规格 D8）。
    """
    环境 = {键: 值 for 键, 值 in os.environ.items() if not 键.startswith("EA_")}
    环境["EA_PORT"] = "不是数字"

    结果 = subprocess.run(
        [sys.executable, "-c", "import enterprise_agent.application.api.main"],
        env=环境,
        capture_output=True,
        text=True,
        cwd=str(Path(__file__).resolve().parents[2]),
    )

    assert 结果.returncode != 0, "非法配置必须让进程起不来"
    assert "EA_PORT" in 结果.stderr


# --------------------------------------------------------------------------------------
# 环境隔离矩阵与两条启动期护栏
# （Phase 0.5F-01 · EA-05F01-T03 · Issue #57）
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("环境", "文档", "日志", "细节"),
    [
        (Environment.DEVELOPMENT, True, False, True),
        (Environment.TESTING, True, False, True),
        (Environment.PRODUCTION, False, True, False),
    ],
)
def test_环境矩阵的开关三行(
    环境: Environment, 文档: bool, 日志: bool, 细节: bool
) -> None:
    """环境矩阵的每一格都有实现与用例对应（规格 D5）。"""
    配置 = Settings(
        environment=环境,
        database_url=测试连接串,
        # 生产环境必须配令牌密钥（Phase 1.1 护栏）—— 非生产环境配不配都行。
        **cast(
            Any,
            {"auth_token_secret": 生产令牌密钥}
            if 环境 is Environment.PRODUCTION
            else {},
        ),
    )

    assert 配置.openapi_docs_enabled is 文档
    assert 配置.use_json_logging is 日志
    assert 配置.include_error_details is 细节


@pytest.mark.parametrize("环境", [Environment.DEVELOPMENT, Environment.PRODUCTION])
def test_开发与生产环境的连接目标不受本机限制(环境: Environment) -> None:
    """「仅限本机」只约束 testing 环境（规格 D5）。"""
    配置 = Settings(
        environment=环境,
        database_url="postgresql://tester:pw@db.example.com:5432/test_db",
        **cast(
            Any,
            {"auth_token_secret": 生产令牌密钥}
            if 环境 is Environment.PRODUCTION
            else {},
        ),
    )

    assert 配置.database_url is not None


@pytest.mark.parametrize(
    ("参数", "变量名"),
    [
        ({"database_url": "postgresql://tester:pw@db.example.com:5432/test_db"}, "EA_DATABASE_URL"),
        ({"redis_url": "redis://:pw@db.example.com:6379/0"}, "EA_REDIS_URL"),
    ],
)
def test_testing环境拒绝连非本机地址(参数: dict[str, Any], 变量名: str) -> None:
    """护栏一 —— testing 环境默认**禁止**连非本机地址。

    一次手滑的 ``EA_DATABASE_URL`` 就可能让测试连到生产库（规格 D5）。
    """
    with pytest.raises(ValidationError) as 异常:
        Settings(environment=Environment.TESTING, **参数)

    文本 = str(异常.value)
    assert 变量名 in 文本
    assert "EA_ALLOW_REMOTE_HOSTS" in 文本


@pytest.mark.parametrize("主机", ["127.0.0.1", "localhost", "[::1]"])
def test_testing环境允许连本机地址(主机: str) -> None:
    """本机地址集合放行（``127.0.0.1`` / ``localhost`` / ``::1``）。"""
    配置 = Settings(
        environment=Environment.TESTING,
        database_url=f"postgresql://tester:pw@{主机}:5432/test_db",
    )

    assert 配置.database_url is not None


def test_testing环境显式放行后可连非本机地址() -> None:
    """逃逸开关 —— **默认禁止，例外需显式声明**（规格 D5 护栏一）。"""
    配置 = Settings(
        environment=Environment.TESTING,
        database_url="postgresql://tester:pw@db.example.com:5432/test_db",
        allow_remote_hosts=["db.example.com"],
    )

    assert 配置.allow_remote_hosts == ["db.example.com"]


def test_放行开关默认不放行任何主机() -> None:
    """默认拒绝 —— 放行清单默认为空。"""
    assert Settings().allow_remote_hosts == []


def test_放行开关可由环境变量提供(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_ALLOW_REMOTE_HOSTS`` 用逗号分隔的主机清单。"""
    monkeypatch.setenv("EA_ALLOW_REMOTE_HOSTS", "db.example.com, cache.example.com")

    配置 = Settings(environment=Environment.TESTING)

    assert 配置.allow_remote_hosts == ["db.example.com", "cache.example.com"]


def test_放行开关留空视为未设置(monkeypatch: pytest.MonkeyPatch) -> None:
    """空串 = 未设置 = 不放行任何主机。"""
    monkeypatch.setenv("EA_ALLOW_REMOTE_HOSTS", "")

    配置 = Settings(environment=Environment.TESTING)

    assert 配置.allow_remote_hosts == []


def test_生产环境拒绝显式开启文档() -> None:
    """护栏二 —— 生产接口文档属信息暴露，由配置**拒绝**（规格 D5）。

    默认关闭只是「恰好」挡住 —— 显式环境变量能把它打开。
    """
    with pytest.raises(ValidationError) as 异常:
        Settings(
            environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
            database_url=测试连接串,
            enable_openapi_docs=True,
        )

    文本 = str(异常.value)
    assert "EA_ENABLE_OPENAPI_DOCS" in 文本
    assert "生产环境" in 文本


def test_生产环境文档留空即通过() -> None:
    """留空 = 由环境自动决定 = 生产关闭文档（不是错误）。"""
    配置 = Settings(
        environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
        database_url=测试连接串,
        enable_openapi_docs=None,
    )

    assert 配置.openapi_docs_enabled is False


def test_不按环境加载配置文件() -> None:
    """**不引入**按环境加载不同配置文件的能力（规格 D5「不做」条目）。"""
    assert Settings.model_config.get("env_file") is None


def test_运行期改环境变量不影响已启动进程(monkeypatch: pytest.MonkeyPatch) -> None:
    """配置在进程生命周期内**不可变**（规格 D7(1) / #58 验收项）。

    已构造的配置对象**不跟随**环境变量变化 —— 运行期改环境变量只影响
    **之后**新建的实例。
    """
    monkeypatch.setenv("EA_PORT", "9101")
    配置 = Settings()

    monkeypatch.setenv("EA_PORT", "9999")

    assert 配置.port == 9101, "已启动进程的配置不得随环境变量变化"
    assert Settings().port == 9999, "新构造的实例才读新的环境变量"



# --------------------------------------------------------------------------------------
# Phase 1.0 · EA-1000-T03：模型接入参数 / 执行上限 / 开发态身份
# --------------------------------------------------------------------------------------


def test_模型接入参数取默认值() -> None:
    """模型接入参数有**明确的默认值**（规格 §13.7）。

    默认值意味着「未配置」——「模型不可用」是**部署形态**，不是配置错误
    （规格 §五已确认裁决 #1）。
    """
    配置 = Settings()

    assert 配置.model_base_url == ""
    assert 配置.model_name == ""
    assert 配置.model_api_key is None
    assert 配置.model_timeout_seconds == 30.0


def test_执行上限取默认值() -> None:
    """执行上限的默认值即规格 §13.7 的表格值。"""
    配置 = Settings()

    assert 配置.agent_max_iterations == 10
    assert 配置.agent_execution_timeout_seconds == 120.0
    assert 配置.agent_max_query_length == 4000


def test_开发态身份取默认值() -> None:
    """开发态身份默认**全空** —— 不预置任何租户与用户。"""
    配置 = Settings()

    assert 配置.dev_identity_tenant_id == ""
    assert 配置.dev_identity_user_id == ""
    assert 配置.dev_identity_roles == []


@pytest.mark.parametrize(
    ("变量名", "字段名", "原始值", "期望值"),
    [
        ("EA_MODEL_BASE_URL", "model_base_url", "https://api.example.com/v1", "https://api.example.com/v1"),
        ("EA_MODEL_NAME", "model_name", "gpt-4o-mini", "gpt-4o-mini"),
        ("EA_MODEL_TIMEOUT_SECONDS", "model_timeout_seconds", "12.5", 12.5),
        ("EA_AGENT_MAX_ITERATIONS", "agent_max_iterations", "3", 3),
        ("EA_AGENT_EXECUTION_TIMEOUT_SECONDS", "agent_execution_timeout_seconds", "45.0", 45.0),
        ("EA_AGENT_MAX_QUERY_LENGTH", "agent_max_query_length", "100", 100),
        ("EA_DEV_IDENTITY_TENANT_ID", "dev_identity_tenant_id", "t-1", "t-1"),
        ("EA_DEV_IDENTITY_USER_ID", "dev_identity_user_id", "u-1", "u-1"),
    ],
)
def test_新增配置项可由环境变量覆盖(
    monkeypatch: pytest.MonkeyPatch,
    变量名: str,
    字段名: str,
    原始值: str,
    期望值: Any,
) -> None:
    """新增的每一项都能经环境变量覆盖（加载优先级与既有项一致）。"""
    monkeypatch.setenv(变量名, 原始值)

    配置 = Settings()

    assert getattr(配置, 字段名) == 期望值


def test_模型APIKey可由环境变量提供(monkeypatch: pytest.MonkeyPatch) -> None:
    """API Key 经环境变量提供 —— 值以机密类型承载。"""
    monkeypatch.setenv("EA_MODEL_API_KEY", "sk-测试密钥")

    配置 = Settings()

    assert 配置.model_api_key is not None
    assert 配置.model_api_key.get_secret_value() == "sk-测试密钥"
    assert 配置.redacted()["model_api_key"] == "***"


def test_开发态角色支持逗号分隔(monkeypatch: pytest.MonkeyPatch) -> None:
    """角色清单沿用 ``cors_origins`` 的既有写法 —— 逗号分隔。"""
    monkeypatch.setenv("EA_DEV_IDENTITY_ROLES", "admin, auditor ,")

    配置 = Settings()

    assert 配置.dev_identity_roles == ["admin", "auditor"]


def test_开发态角色留空视为未设置(monkeypatch: pytest.MonkeyPatch) -> None:
    """留空 = 未设置 = 空角色集 —— 不报错。"""
    monkeypatch.setenv("EA_DEV_IDENTITY_ROLES", "")

    assert Settings().dev_identity_roles == []


def test_模型接入参数留空不触发配置错误(monkeypatch: pytest.MonkeyPatch) -> None:
    """留空**不**是配置错误 —— 进程照常启动（规格 §五已确认裁决 #1）。"""
    monkeypatch.setenv("EA_MODEL_BASE_URL", "")
    monkeypatch.setenv("EA_MODEL_NAME", "")
    monkeypatch.setenv("EA_MODEL_API_KEY", "")

    配置 = Settings()

    assert 配置.model_base_url == ""
    assert 配置.model_name == ""
    assert 配置.model_api_key is None


@pytest.mark.parametrize(
    ("字段名", "值"),
    [
        ("dev_identity_tenant_id", "t-1"),
        ("dev_identity_user_id", "u-1"),
        ("dev_identity_roles", ["admin"]),
    ],
)
def test_生产环境配置开发态身份被拒绝(字段名: str, 值: Any) -> None:
    """**场景 #9**：production 配置任一开发态身份 → **构造期失败**。

    开发态身份是**写死**的租户与用户 —— 生产环境配了它就等于以同一个
    固定身份对外服务，且不会有任何提示（ADR-0026 D6）。
    """
    with pytest.raises(ValidationError) as 异常:
        Settings(
            environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
            database_url=测试连接串,
            **{字段名: 值},
        )

    文本 = str(异常.value)
    assert "EA_DEV_IDENTITY" in 文本, f"错误消息未点名环境变量: {文本}"
    assert "生产环境禁止配置开发态身份" in 文本


def test_生产环境未配置开发态身份则通过() -> None:
    """生产环境不配开发态身份 → 正常构造。"""
    配置 = Settings(
        environment=Environment.PRODUCTION,
        auth_token_secret=生产令牌密钥,
        database_url=测试连接串,
    )

    assert 配置.dev_identity_tenant_id == ""


def test_非生产环境允许配置开发态身份() -> None:
    """development / testing 环境**允许**配置开发态身份 —— 那正是它们的用途。"""
    配置 = Settings(
        environment=Environment.DEVELOPMENT,
        dev_identity_tenant_id="t-1",
        dev_identity_user_id="u-1",
        dev_identity_roles=["admin"],
    )

    assert 配置.dev_identity_tenant_id == "t-1"


def test_既有生产护栏未被破坏() -> None:
    """新增的第五条模型级规则**不得**削弱既有的四条（规格 §14.2 场景 #9 同批）。"""
    # 护栏一：生产必填数据库连接串
    with pytest.raises(ValidationError) as 异常:
        Settings(environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥)
    assert "EA_DATABASE_URL" in str(异常.value)

    # 护栏二：CORS 通配 + 凭据
    with pytest.raises(ValidationError) as 异常:
        Settings(
            environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
            database_url=测试连接串,
            cors_origins=["*"],
            cors_allow_credentials=True,
        )
    assert "CORS" in str(异常.value)

    # 护栏三：显式开启 OpenAPI
    with pytest.raises(ValidationError) as 异常:
        Settings(
            environment=Environment.PRODUCTION, auth_token_secret=生产令牌密钥,
            database_url=测试连接串,
            enable_openapi_docs=True,
        )
    assert "OpenAPI" in str(异常.value)
