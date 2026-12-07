"""Worker 配置项与装配护栏的单元测试（Phase 2.0b · 切片 B · EA-2B0-T08）。

覆盖票面（``EA-2B0-T08`` §6）要求的四条：

1. **缺 ``EA_RABBITMQ_URL``** → Worker 装配抛错；
2. **心跳间隔越界** → 抛错（且抛的是**可分支判断**的装配期异常）；
3. **实例标识** —— 未配置时派生「主机名 + 进程号」，配置了则以配置值为准；
4. **脱敏视图**里 MQ 口令是 ``***``。

外加两条**把配置面钉死**的断言：

* 配置项默认值与规格 §12 **逐字一致**（默认值漂了没人报错）；
* Worker 角色的资源集合**含 RabbitMQ、不含 Redis**（裁决 J2 / D15）。

**不连任何外部依赖** —— 装配护栏在**建立连接之前**就触发，
因此单元层完全能覆盖（这正是「启动期失败」的定义）。

**环境变量先清干净** —— 用例断言的是**默认值**与**显式传参**，
不能让开发机 shell 里恰好存在的 ``EA_WORKER_*`` 把它们改掉。
"""

from __future__ import annotations

import os
import socket
from typing import Any, cast

import pytest
from apps.agent_worker.errors import WorkerConfigurationError
from apps.agent_worker.options import WorkerOptions, build_worker_options
from apps.assembly import assemble_worker_components, ensure_rabbitmq_configured
from pydantic import SecretStr

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.rabbitmq.resource import RabbitMQResource
from enterprise_agent.infrastructure.redis.resource import RedisResource
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
    find_rabbitmq_resource,
)

pytestmark = [pytest.mark.unit]

#: 一条**合法**的 MQ 连接串（只用于配置层校验，不建立连接）。
_合法连接串 = "amqp://ea_test:test-only-pw@127.0.0.1:15673/"

#: 与 Worker 相关的环境变量名 —— 用例前一律清掉。
_Worker变量 = (
    "EA_RABBITMQ_URL",
    "EA_WORKER_POOL_TYPE",
    "EA_WORKER_INSTANCE_ID",
    "EA_WORKER_MAX_CONCURRENCY",
    "EA_WORKER_LEASE_TTL_SECONDS",
    "EA_WORKER_HEARTBEAT_INTERVAL_SECONDS",
)


@pytest.fixture(autouse=True)
def _清空Worker环境变量(monkeypatch: pytest.MonkeyPatch) -> None:
    """清掉 ``EA_WORKER_*`` 与 ``EA_RABBITMQ_URL`` —— 让默认值真的取默认值。"""
    for 变量名 in _Worker变量:
        monkeypatch.delenv(变量名, raising=False)


def _配置(**覆盖: object) -> Settings:
    """构造一份确定的进程配置（不读环境变量）。"""
    参数: dict[str, object] = {"rabbitmq_url": None}
    参数.update(覆盖)
    return Settings(**参数)  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# 启动期护栏一：缺 EA_RABBITMQ_URL
# --------------------------------------------------------------------------------------


def test_未配置MQ地址时Worker拒绝启动() -> None:
    """**没有 MQ 就既不能消费也不能投递** —— 起不来比「起来也不干活」好。"""
    配置 = _配置()

    assert 配置.rabbitmq_url is None

    with pytest.raises(WorkerConfigurationError, match="EA_RABBITMQ_URL"):
        ensure_rabbitmq_configured(配置)


@pytest.mark.asyncio
async def test_未配置MQ地址时Worker组件无法装配() -> None:
    """``assemble_worker_components`` 在**组装任何组件之前**就拒绝。

    **装配顺序即纪律** —— 先查护栏，再开通道：护栏失败时不应该已经
    在 Broker 上开了两个 Channel。
    """
    with pytest.raises(WorkerConfigurationError, match="EA_RABBITMQ_URL"):
        await assemble_worker_components(
            settings=_配置(),
            # **护栏先触发** —— 后三个参数的值用不到。
            session_factory=cast(Any, None),
            rabbitmq=cast(Any, None),
            executor=cast(Any, None),
            options=WorkerOptions(instance_id="test-worker"),
        )


def test_配置了MQ地址时护栏放行() -> None:
    """配置齐了就不该拦 —— 护栏不是「永远拒绝」。"""
    配置 = _配置(rabbitmq_url=SecretStr(_合法连接串))

    ensure_rabbitmq_configured(配置)  # 不抛异常即为通过


# --------------------------------------------------------------------------------------
# 启动期护栏二：心跳间隔 < 租约时长 / 2
# --------------------------------------------------------------------------------------


def test_心跳间隔达到租约时长一半时拒绝启动() -> None:
    """**边界也要拒绝** —— 恰好等于一半时租约同样会在两次心跳之间过期。"""
    配置 = _配置(
        worker_lease_ttl_seconds=60.0,
        worker_heartbeat_interval_seconds=30.0,
    )

    with pytest.raises(WorkerConfigurationError, match="heartbeat_interval_seconds"):
        build_worker_options(配置)


def test_心跳间隔越界抛的是可分支判断的装配异常() -> None:
    """异常类型必须是 :class:`WorkerConfigurationError`。

    **为什么不是裸 ValueError** —— 调用方要能区分「配置错了」（部署问题）
    与「运行时故障」（要重试），靠匹配消息文本分支是最脆的分法。
    """
    配置 = _配置(
        worker_lease_ttl_seconds=60.0,
        worker_heartbeat_interval_seconds=45.0,
    )

    with pytest.raises(WorkerConfigurationError):
        build_worker_options(配置)


def test_心跳间隔合法时装配通过() -> None:
    """合法组合不该被拦 —— 护栏不能变成「一律拒绝」。"""
    配置 = _配置(
        worker_lease_ttl_seconds=60.0,
        worker_heartbeat_interval_seconds=15.0,
    )

    选项 = build_worker_options(配置)

    assert 选项.heartbeat_interval_seconds == 15.0
    assert 选项.lease_ttl_seconds == 60.0


# --------------------------------------------------------------------------------------
# 实例标识
# --------------------------------------------------------------------------------------


def test_未配置实例标识时按主机名与进程号派生() -> None:
    """**派生规则是「主机名 + 进程号」** —— 同机多实例天然不冲突。"""
    选项 = build_worker_options(_配置())

    assert 选项.instance_id == f"{socket.gethostname()}-{os.getpid()}"
    assert 选项.hostname == socket.gethostname()


def test_配置了实例标识时以配置值为准() -> None:
    """显式配置优先 —— 进程重启后靠它找回自己的 Worker 行。"""
    选项 = build_worker_options(_配置(worker_instance_id="agent-worker-01"))

    assert 选项.instance_id == "agent-worker-01"


def test_实例标识配置为空串时回落派生() -> None:
    """空串 = 未设置 —— 环境变量留空的写法（``EA_WORKER_INSTANCE_ID=``）
    不该造出一个**空串**实例标识（那会让所有实例撞唯一键）。"""
    选项 = build_worker_options(_配置(worker_instance_id=""))

    assert 选项.instance_id == f"{socket.gethostname()}-{os.getpid()}"


# --------------------------------------------------------------------------------------
# 配置面
# --------------------------------------------------------------------------------------


def test_Worker配置项默认值与规格逐字一致() -> None:
    """默认值来自规格 §12 —— **漂了没人报错**，所以钉死在这里。"""
    配置 = _配置()

    assert 配置.worker_pool_type == "agent"
    assert 配置.worker_instance_id is None
    assert 配置.worker_max_concurrency == 4
    assert 配置.worker_lease_ttl_seconds == 60.0
    assert 配置.worker_heartbeat_interval_seconds == 15.0


def test_Worker配置项可由环境变量装配(monkeypatch: pytest.MonkeyPatch) -> None:
    """环境变量名与字段名**一一对应**（``EA_`` 前缀 + 字段名大写）。"""
    monkeypatch.setenv("EA_WORKER_POOL_TYPE", "tool")
    monkeypatch.setenv("EA_WORKER_INSTANCE_ID", "worker-from-env")
    monkeypatch.setenv("EA_WORKER_MAX_CONCURRENCY", "8")
    monkeypatch.setenv("EA_WORKER_LEASE_TTL_SECONDS", "90")
    monkeypatch.setenv("EA_WORKER_HEARTBEAT_INTERVAL_SECONDS", "20")

    配置 = Settings()

    assert 配置.worker_pool_type == "tool"
    assert 配置.worker_instance_id == "worker-from-env"
    assert 配置.worker_max_concurrency == 8
    assert 配置.worker_lease_ttl_seconds == 90.0
    assert 配置.worker_heartbeat_interval_seconds == 20.0


def test_并发上限下界为一() -> None:
    """并发上限 < 1 在**配置层**就被拒 —— 装配层不该收到非法值。"""
    with pytest.raises(ValueError):
        _配置(worker_max_concurrency=0)


def test_池类型取值在配置层就收窄() -> None:
    """**拼错的池类型在启动期就该暴露** —— 不该等到登记 Worker 行时
    才被 DDL 的 CHECK 约束拒绝（那时进程已经起来了）。"""
    with pytest.raises(ValueError):
        _配置(worker_pool_type="agnet")


def test_实例标识为空串时归一为未设置() -> None:
    """``EA_WORKER_INSTANCE_ID=``（空串）= **未设置** —— 与本模块的
    既有口径一致；空串标识会去撞唯一键。"""
    配置 = _配置(worker_instance_id="   ")

    assert 配置.worker_instance_id is None
    assert build_worker_options(配置).instance_id == f"{socket.gethostname()}-{os.getpid()}"


def test_脱敏视图里的MQ口令是掩码() -> None:
    """连接串整体按机密承载 —— 视图里只会出现 ``***``。"""
    配置 = _配置(rabbitmq_url=SecretStr(_合法连接串))

    视图 = 配置.redacted()

    assert 视图["rabbitmq_url"] == "***"
    assert _合法连接串 not in str(视图)


# --------------------------------------------------------------------------------------
# 资源集合（裁决 J2 / D15）
# --------------------------------------------------------------------------------------


def test_Worker资源集合含RabbitMQ与Redis() -> None:
    """Worker 既消费又投递 → **必须有 MQ**；Redis 属切片 C，**现在要**。

    **Redis 于 Phase 2.0c 切片 C 进入**（ADR-0042 D7）—— Worker 要发布
    执行事件通知、订阅取消请求。切片 B 的 D9 是**为本切片预留的临时排除**。

    **Redis 仍可选** —— 未配置 URL 时资源保持「未启用」，不阻断启动。
    """
    资源 = build_resources(ProcessRole.WORKER, _配置())

    assert find_rabbitmq_resource(资源) is not None
    assert any(isinstance(项, RedisResource) for 项 in 资源)
    assert any(isinstance(项, RabbitMQResource) for 项 in 资源)


def test_API资源集合不含RabbitMQ() -> None:
    """API 进程不需要 MQ —— **别顺带建一个自己用不上的客户端**。"""
    资源 = build_resources(ProcessRole.API, _配置(rabbitmq_url=SecretStr(_合法连接串)))

    assert not any(isinstance(项, RabbitMQResource) for 项 in 资源)
