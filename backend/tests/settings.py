"""测试全局配置入口。

集中读取环境变量，避免各 conftest 各自读环境、各自兜底默认值 ——
**默认值不一致是测试环境问题最常见的来源**（一处连 15432、一处连 5432，
最后排查半天才发现连的不是同一个实例）。

所有配置项在此定义一次，其余模块一律从这里导入，**不再自行 os.environ.get**。

安全约定（详见 :mod:`tests.integration.database.safety`）：

* 只认 ``EA_TEST_*`` 前缀的变量 —— **绝不**读取 ``DATABASE_URL`` /
* ``POSTGRES_URL`` 之类的通用变量，避免测试被通用配置误导连到生产库；
* 缺少测试数据库配置时**明确失败**，不猜测连接地址。

应用进程配置（FastAPI 骨架）同样集中在这里构造，见
:func:`build_app_settings` —— 应用的 ``Settings`` 走 ``EA_*`` 前缀，
但测试**不读环境变量**，而是显式构造一份确定性配置。

Redis 测试配置同样集中在这里（``test_redis_url()``）—— 独立测试实例的
地址与口令只此一处声明，其余模块一律从这里取用。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from enterprise_agent.infrastructure.config.settings import Environment, Settings

#: 仓库根目录（backend/ 的上一级）。
REPO_ROOT = Path(__file__).resolve().parents[2]

#: 缺省管理库连接串 —— 指向 deploy/compose/compose.test.yaml 起的
#: **独立测试实例**（本机 15432，与开发库 5432 完全隔离）。
#:
#: 这不是「猜测」：它是仓库内唯一的、显式声明的测试实例地址。
#: 若要连别的实例，必须用 ``EA_TEST_ADMIN_DATABASE_URL`` 显式覆盖。
DEFAULT_ADMIN_DATABASE_URL = "postgresql://ea_test:testpass@127.0.0.1:15432/postgres"

#: 测试用 PostgreSQL 的「管理库」连接串（用于 CREATE/DROP DATABASE）。
#: 读取入口见本模块，其余模块一律从这里导入。
ADMIN_DATABASE_URL = os.environ.get("EA_TEST_ADMIN_DATABASE_URL") or DEFAULT_ADMIN_DATABASE_URL

#: psql 客户端路径（init_db.sql 里的 \ir 是 psql 元命令，必须用 psql 跑）。
PSQL_BINARY = os.environ.get("EA_TEST_PSQL") or shutil.which("psql")

#: 允许把测试指向**非本机**管理库时必须显式设置（见 safety.check_admin_target）。
#: 默认禁止：测试误连到远端实例 → 建库/删库会作用在别人的服务器上。
ALLOW_NONLOCAL_ADMIN = os.environ.get("EA_TEST_ALLOW_NONLOCAL_ADMIN") == "1"

#: 允许在**非本机**实例的受保护库（postgres / template1）上执行破坏性脚本时
#: 必须显式设置。本机测试实例无需设置（默认配置即可运行）。
ALLOW_DESTRUCTIVE = os.environ.get("EA_TEST_ALLOW_DESTRUCTIVE") == "1"

#: 本机地址白名单 —— 测试只允许连本机的独立测试实例。
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# --------------------------------------------------------------------------------------
# Redis 测试配置（Phase 0.5D-01）
# --------------------------------------------------------------------------------------

#: 缺省 Redis 测试连接串 —— 指向 deploy/compose/compose.test.yaml 起的
#: **独立测试实例**（本机 16379，与开发栈 6379 完全隔离）。
#:
#: 口令是**测试专用的一次性值**，与开发 / 生产环境的口令无任何关系；
#: 该实例只监听 127.0.0.1、数据目录在 tmpfs，容器销毁即消失。
#:
#: 这不是「猜测」：它是仓库内唯一的、显式声明的测试实例地址。
#: 若要连别的实例，必须用 ``EA_TEST_REDIS_URL`` 显式覆盖。
DEFAULT_TEST_REDIS_URL = "redis://:redis-test-only-pw@127.0.0.1:16379/0"


def test_redis_url() -> str:
    """读取测试用 Redis 连接串。

    **每次调用都读环境变量** —— 这是本工程里 Redis 测试配置的**唯一**
    读取入口。刻意**不**再提供「导入期求值一次」的模块常量：
    两套口径并存时，同一份配置会在**两个不同的时机**生效
    （夹具拿的是导入期快照、用例拿的是实时读取），
    于是「改了环境变量却没生效」这类问题极难排查。

    只认 ``EA_TEST_REDIS_URL`` —— **绝不**读取 ``REDIS_URL`` 之类的通用变量。
    """
    return os.environ.get("EA_TEST_REDIS_URL") or DEFAULT_TEST_REDIS_URL

# --------------------------------------------------------------------------------------
# RabbitMQ 测试配置（Phase 2.0b · 切片 B）
# --------------------------------------------------------------------------------------

#: 缺省 RabbitMQ 测试连接串 —— 指向 deploy/compose/compose.test.yaml 起的
#: **独立测试实例**（本机 15673，与开发栈的 5672 完全隔离）。
#:
#: 口令是**测试专用的一次性值**，与开发 / 生产环境的口令无任何关系；
#: 该实例只监听 127.0.0.1、数据目录在 tmpfs，容器销毁即消失。
DEFAULT_TEST_RABBITMQ_URL = "amqp://ea_test:test-only-pw@127.0.0.1:15673/"


def test_rabbitmq_url() -> str:
    """读取测试用 RabbitMQ 连接串。

    **每次调用都读环境变量** —— 与 :func:`test_redis_url` 同一纪律：
    两套口径并存时，同一份配置会在**两个不同的时机**生效。

    只认 ``EA_TEST_RABBITMQ_URL`` —— **绝不**读取 ``RABBITMQ_URL`` 之类
    的通用变量（那会让人误连到开发 / 生产 Broker）。
    """
    return os.environ.get("EA_TEST_RABBITMQ_URL") or DEFAULT_TEST_RABBITMQ_URL


#: 允许在测试中使用的通用环境变量前缀 —— 仅用于**主动拒绝**，
#: 保证测试不会因为外部环境里存在 ``DATABASE_URL`` 就被误导。
GENERIC_URL_ENV_VARS = (
    "DATABASE_URL",
    "POSTGRES_URL",
    "POSTGRES_DSN",
    "PG_URL",
    "PG_DSN",
)


def generic_url_env_vars_present() -> tuple[str, ...]:
    """返回当前环境中**已设置**的通用数据库 URL 变量名。

    测试**不读取**这些变量的值，只在报告里提示它们的存在 ——
    避免开发者以为「设了 DATABASE_URL 就能改测试目标」。

    :return: 已设置的变量名元组；没有则为空元组。
    """
    return tuple(name for name in GENERIC_URL_ENV_VARS if os.environ.get(name))


#: 要求**必须显式**配置测试库地址（置 ``1`` 启用）。
#:
#: 默认不启用：仓库已显式声明了唯一的测试实例地址
#: （``deploy/compose/compose.test.yaml``，本机 15432），直接用它不算「猜测」。
#: 置 1 后，未设置 ``EA_TEST_ADMIN_DATABASE_URL`` 的运行会**直接失败** ——
#: 用于 CI 等「绝不允许依赖本机默认值」的场景。
REQUIRE_EXPLICIT_ADMIN_URL = os.environ.get("EA_TEST_REQUIRE_EXPLICIT_ADMIN_URL") == "1"


# --------------------------------------------------------------------------------------
# 应用进程配置（FastAPI 骨架）
# --------------------------------------------------------------------------------------

#: 测试运行环境标识 —— 应用配置的 ``EA_ENVIRONMENT`` 取值。
TEST_ENVIRONMENT = "testing"

#: **占位**连接串 —— 供「生产环境」场景的测试构造配置用。
#:
#: 生产环境强制要求 ``EA_DATABASE_URL``（ADR-0022 D2），因此构造生产配置时
#: 必须给一个连接串。这里指向测试实例上一个**不存在的库**：
#: 引擎是惰性的（不主动连库），即便被连上也只会得到「库不存在」，
#: 不会碰到任何真实数据。
测试占位连接串 = "postgresql://ea_test:testpass@127.0.0.1:15432/ea_test_placeholder"


def build_app_settings(**overrides: object) -> Settings:
    """构造**确定性**的测试用进程配置。

    所有配置项都**显式给值** —— pydantic-settings 里构造参数优先级高于环境变量，
    因此开发者本机残留的 ``EA_*`` 变量不会污染测试结果。

    :param overrides: 需要覆盖的配置项。
    """
    values: dict[str, object] = {
        "environment": Environment.TESTING,
        "app_name": "enterprise-agent-test",
        "app_version": "0.1.0-test",
        "host": "127.0.0.1",
        "port": 0,
        "api_prefix": "/api/v1",
        "health_prefix": "/health",
        "log_level": "WARNING",
        "log_json": False,
        "cors_origins": ["http://localhost:5173"],
        "cors_allow_credentials": True,
        "enable_openapi_docs": True,
        "request_id_header": "X-Request-ID",
        "accept_incoming_request_id": True,
        "max_request_id_length": 64,
        "health_probe_timeout_seconds": 2.0,
        "health_probe_cache_ttl_seconds": 5.0,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]
