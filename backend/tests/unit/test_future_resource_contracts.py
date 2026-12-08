"""未来资源接入契约的固化测试（**本阶段不实现任何客户端**）。

（Phase 0.6-01 · EA-0601-T08 · Issue #70）

票面要求把「将来接入 RabbitMQ / Milvus / MinIO 时必须满足什么」
从**文档里的约定**变成**仓库里可执行的扩展点**。

覆盖验收标准：

* 三类未来资源的接入契约以**可评审**的形式固化在仓库中；
* **RabbitMQ 的连接 / Channel 分离规则**写明；
* **Milvus 逐 collection、MinIO 逐 bucket** 的隔离纪律写明；
* 契约与架构守卫的 SDK 归属表**一一对应**（预留条目不误报）；
* **未新增**任何第三方依赖、配置项、环境变量模板条目、测试栈实例。

.. note::
   **Phase 1.0 更新**：生产依赖与配置项的基线已随
   ``langgraph`` / ``langchain-core`` / ``httpx`` 与 10 项模型 / 执行 /
   身份配置**整体上移** —— 断言改为「与当前基线逐项比对」，
   仍然守住「多一项少一项都要有人看见」。

**本阶段刻意没有客户端实现** —— 因此这里断言的是「契约数据」
与「依赖 / 配置清单未变」，而不是任何运行时行为。
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.future_contracts import (
    FUTURE_RESOURCE_CONTRACTS,
    HEALTH_CHECK_COMMON_CLAUSES,
    ResourceContract,
)

pytestmark = [pytest.mark.unit, pytest.mark.contract]

后端根 = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------------------
# 契约本身
# --------------------------------------------------------------------------------------


def test_四类未来资源都有契约() -> None:
    """RabbitMQ / Checkpointer / Milvus / MinIO 四类**逐一**登记 —— 抽样验证等于放任遗漏。

    **Checkpointer 于 Phase 2.0c 切片 C 落地**（ADR-0042 D11）——
    它的发行名（``langgraph-checkpoint-postgres``）与 import 名
    （``langgraph.checkpoint.postgres``）不同，故契约表同时登记两者。
    """
    assert set(FUTURE_RESOURCE_CONTRACTS) == {
        "rabbitmq",
        "checkpointer",
        "milvus",
        "minio",
    }


def test_契约条目结构完整() -> None:
    """每条契约都必须写全各个维度 —— 缺一项就等于没写。"""
    for 名称, 契约 in FUTURE_RESOURCE_CONTRACTS.items():
        assert isinstance(契约, ResourceContract)
        assert 契约.name == 名称
        assert 契约.sdk, f"{名称} 未登记 SDK"
        assert 契约.owner_path, f"{名称} 未登记未来实现归属路径"
        assert 契约.rules, f"{名称} 未写明任何契约条款"


def test_rabbitmq_连接与Channel分离() -> None:
    """RabbitMQ：**连接与 Channel 分离** —— Channel 不进程级共享。"""
    契约 = FUTURE_RESOURCE_CONTRACTS["rabbitmq"]

    assert 契约.connection_scope == "process", "连接必须进程级持有"
    assert 契约.channel_scope == "scope", "Channel 不得进程级共享"


def test_rabbitmq_先关Channel再关连接() -> None:
    """释放顺序：**先关 Channel 再关连接** —— 顺序反了会丢消息。"""
    契约 = FUTURE_RESOURCE_CONTRACTS["rabbitmq"]

    assert 契约.release_order == ("channel", "connection")


def test_rabbitmq_订阅型是惰性连接的例外() -> None:
    """订阅型资源是惰性连接原则的**例外** —— 必须显式登记。"""
    契约 = FUTURE_RESOURCE_CONTRACTS["rabbitmq"]

    assert 契约.lazy_connect is False
    assert 契约.lazy_connect_exception is True


def test_milvus_进程内单例且自带MinIO独立() -> None:
    """Milvus：进程内单例；**应用侧 MinIO 与 Milvus 自带的 MinIO 是两个实例**。"""
    契约 = FUTURE_RESOURCE_CONTRACTS["milvus"]

    assert 契约.client_scope == "process"
    assert 契约.separate_from_builtin_minio is True


def test_minio_进程内单例() -> None:
    """MinIO：客户端由进程内单例持有。"""
    契约 = FUTURE_RESOURCE_CONTRACTS["minio"]

    assert 契约.client_scope == "process"


def test_测试隔离纪律逐项写明() -> None:
    """隔离纪律：Milvus **逐用例独立 collection**，MinIO **逐用例独立 bucket**。"""
    milvus = FUTURE_RESOURCE_CONTRACTS["milvus"]
    minio = FUTURE_RESOURCE_CONTRACTS["minio"]

    assert milvus.test_isolation_unit == "collection"
    assert minio.test_isolation_unit == "bucket"


def test_条款文本覆盖关键约束() -> None:
    """契约**条款文本**必须点到关键约束 —— 供评审直接阅读。"""
    rabbitmq条款 = " ".join(FUTURE_RESOURCE_CONTRACTS["rabbitmq"].rules)
    assert "Channel" in rabbitmq条款
    assert "连接" in rabbitmq条款

    milvus条款 = " ".join(FUTURE_RESOURCE_CONTRACTS["milvus"].rules)
    assert "collection" in milvus条款

    minio条款 = " ".join(FUTURE_RESOURCE_CONTRACTS["minio"].rules)
    assert "bucket" in minio条款


def test_每条契约都带健康检查条款() -> None:
    """每条未来资源的契约都必须写明**健康检查条款**（规格 §13.2）。

    「将来接入时怎么探」在接入当天会被重新发明一遍 ——
    条款先行，接入时对着抄。
    """
    for 名称, 契约 in FUTURE_RESOURCE_CONTRACTS.items():
        条款 = " ".join(契约.rules)
        assert "健康检查" in 条款, f"{名称} 的契约未写明健康检查条款"
        for 通用条款 in HEALTH_CHECK_COMMON_CLAUSES:
            assert 通用条款 in 契约.rules, f"{名称} 的契约缺少通用健康检查条款"


def test_通用健康检查条款内容() -> None:
    """通用条款必须点到：不新建连接池 / 有超时 / 缓存与并发合并 / 失败也缓存。"""
    条款 = " ".join(HEALTH_CHECK_COMMON_CLAUSES)

    assert "不新建客户端" in 条款
    assert "超时" in 条款
    assert "TTL" in 条款
    assert "并发合并" in 条款
    assert "失败也缓存" in 条款


def test_归属路径符合分层规范() -> None:
    """未来实现的归属路径必须落在**基础设施层**之下 —— 不反向依赖。"""
    for 契约 in FUTURE_RESOURCE_CONTRACTS.values():
        assert 契约.owner_path[0] == "infrastructure"


# --------------------------------------------------------------------------------------
# 本阶段「什么都没加」的断言
# --------------------------------------------------------------------------------------


def _生产依赖清单() -> list[str]:
    """收集 ``pyproject.toml`` 的生产依赖声明。"""
    数据 = tomllib.loads((后端根 / "pyproject.toml").read_text(encoding="utf-8"))
    项目 = 数据["project"]
    assert isinstance(项目, dict)
    依赖 = 项目["dependencies"]
    assert isinstance(依赖, list)
    return [str(项) for 项 in 依赖]


def test_未新增生产依赖() -> None:
    """生产依赖逐项比对 —— **一个都不许多**。

    三类未来资源的 SDK（aio-pika / pymilvus / minio）**尚未落地**，
    落地时再逐个引入（Minimal 策略）。

    **Phase 1.0 更新**：新增三项 —— ``langgraph`` / ``langchain-core``
    （Agent 核心执行运行时，ADR-0026 D3）与 ``httpx``
    （从 test 组**提升**为生产依赖，Integration 层模型实现要用）。
    """
    assert _生产依赖清单() == [
        "aio-pika>=9,<11",
        "fastapi>=0.115,<1.0",
        "httpx>=0.29",
        "langchain-core>=1.2,<2.0",
        "langgraph>=1.2,<2.0",
        "langgraph-checkpoint-postgres==3.2.1",
        "psycopg[binary]>=3.2",
        "pydantic>=2.9,<3",
        "pydantic-settings>=2.5,<3",
        "redis>=5.2,<7.0",
        "sqlalchemy[asyncio]>=2.0,<2.1",
        "uuid6>=2024.7.10",
        "uvicorn[standard]>=0.30",
    ]


def test_配置项数量断言() -> None:
    """配置项数量断言 —— Phase 2.0d 切片 D 新增 7 项配置后为 **67** 项。

    数量断言的作用是「**多一项少一项都要有人看见**」——
    配置面是进程级的唯一入口 silently 增减字段会让部署文档失真。

    **切片 B 全量新增 13 项**（规格 §12）—— T02 落地 **8 项**
    ``EA_RABBITMQ_*``（44 → 52），T08 落地 **5 项** ``EA_WORKER_*``
    （52 → 57）；**切片 C 新增 3 项** —— ``EA_CHECKPOINTER_POOL_MIN_SIZE`` /
    ``EA_CHECKPOINTER_POOL_MAX_SIZE``（连接池参数不得硬编码，守卫规则八）
    与 ``EA_SSE_KEEPALIVE_SECONDS``（57 → 60，ADR-0042 D14）；
    Phase 2.0d 切片 D 再增 7 项（60 → 67，ADR-0045 D3 / ADR-0044 D7）。
    """
    assert len(Settings.model_fields) == 67


def test_未落地资源的SDK未出现在依赖声明中() -> None:
    """**尚未落地**的契约资源，其 SDK **不得**出现在依赖声明里。

    **已落地**的资源（``sdk_landed=True``，当前是 ``aio_pika``）
    反而**必须**出现在依赖声明里 —— 适配器已经落地，依赖却没声明，
    那就是「代码能跑、装不上」。
    """
    # **发行名与导入名不同** —— ``aio-pika``（发行名）↔ ``aio_pika``（导入名）。
    # 比对前统一把连字符换成下划线，两侧才可比。
    声明 = " ".join(_生产依赖清单()).lower().replace("-", "_")

    for 契约 in FUTURE_RESOURCE_CONTRACTS.values():
        # **发行名**才是依赖声明里的那个名字 —— import 名与发行名可以不同
        # （``langgraph-checkpoint-postgres`` ↔ ``langgraph.checkpoint.postgres``）。
        名字 = (契约.distribution or 契约.sdk).lower().replace("-", "_")
        if 契约.sdk_landed:
            assert 名字 in 声明, (
                f"{名字} 已落地但不在依赖声明中 —— 装不上去"
            )
        else:
            assert 名字 not in 声明, (
                f"{名字} 出现在依赖声明中 —— 依赖尚未落地，不应引入"
            )


def test_未新增测试栈实例() -> None:
    """测试栈**只允许**已有依赖的实例 —— Milvus / MinIO 仍未落地，不得新增。

    **RabbitMQ 已落地**（Phase 2.0b 切片 B · EA-2B0-T02 / T09）——
    ``aio-pika`` 进了生产依赖，RabbitMQ 适配器已落地，因此测试栈
    **可以**有 ``rabbitmq-test`` 实例。
    """
    编排 = (
        后端根.parent / "deploy" / "compose" / "compose.test.yaml"
    ).read_text(encoding="utf-8")

    for 服务名 in ("milvus-test", "minio-test"):
        assert 服务名 not in 编排, f"测试栈新增了 {服务名} —— 该依赖尚未落地"

    assert "rabbitmq-test" in 编排, "RabbitMQ 已落地，测试栈必须有 rabbitmq-test 实例"
