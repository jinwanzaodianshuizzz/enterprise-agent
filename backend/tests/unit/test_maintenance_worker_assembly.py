"""Maintenance Worker 进程的装配与护栏单元测试
（Phase 2.0d · 切片 D · EA-2D0-T09）。

覆盖：

1. **``MAINTENANCE`` 角色的资源集合** = Database + RabbitMQ（**不含** Redis）；
2. **进程入口的边界** —— 不直读环境变量（守卫规则七）、
   不 import ``harness``、不 import ``langgraph``（守卫规则十二）；
3. **恢复请求处理器的边界** —— 事件类型复用既有枚举；
4. **拓扑声明用配置项** —— 队列名**不硬编码**。

**恢复动作的真实行为**由
``tests/integration/database/test_recovery_orchestration.py`` 承担。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.resource_sets import (
    ProcessRole,
    build_resources,
)

from .. import settings

pytestmark = [pytest.mark.unit]

#: Maintenance Worker 进程入口的源码路径。
入口路径 = (
    Path(__file__).resolve().parents[2] / "apps" / "maintenance_worker" / "main.py"
)

#: 拓扑模块的源码路径。
拓扑路径 = (
    Path(__file__).resolve().parents[2] / "apps" / "maintenance_worker" / "topology.py"
)


def _配置() -> Settings:
    return settings.build_app_settings()


def _字符串字面量(路径: Path) -> list[str]:
    """返回模块里**除 docstring 外**的字符串字面量。

    **为什么只看字面量** —— 「有没有硬编码队列名」的判定对象是
    **代码里写死的值**，不是文档。docstring 里**正当地**写着拓扑的名字
    （文档性描述），拿全文判定会把**说明**判成违规。
    """
    树 = ast.parse(路径.read_text(encoding="utf-8"))
    字面量: list[str] = []
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Constant) and isinstance(节点.value, str):
            字面量.append(节点.value)
    return 字面量


def _导入(路径: Path) -> list[str]:
    树 = ast.parse(路径.read_text(encoding="utf-8"))
    模块名: list[str] = []
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Import):
            模块名.extend(别名.name for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom):
            assert 节点.module is not None
            模块名.append(节点.module)
    return 模块名


# --------------------------------------------------------------------------------------
# 资源集合
# --------------------------------------------------------------------------------------


def test_MAINTENANCE角色资源集合是数据库加MQ() -> None:
    """``MAINTENANCE`` = **Database + RabbitMQ**（**不含** Redis）。"""
    资源集合 = build_resources(ProcessRole.MAINTENANCE, _配置())

    assert [type(资源).__name__ for 资源 in 资源集合] == [
        "DatabaseResource",
        "RabbitMQResource",
    ]


def test_MAINTENANCE角色按字符串也能取到() -> None:
    """接受等值字符串 —— 与既有角色的口径一致。"""
    资源集合 = build_resources("maintenance", _配置())

    assert len(资源集合) == 2


# --------------------------------------------------------------------------------------
# 进程入口的边界
# --------------------------------------------------------------------------------------


def test_进程入口不直读环境变量() -> None:
    """``apps/`` 下**不得**直读环境变量（守卫规则七）。"""
    源码 = 入口路径.read_text(encoding="utf-8")

    assert "os.environ" not in 源码
    assert "os.getenv" not in 源码


def test_进程入口不导入Harness() -> None:
    """Maintenance Worker **不参与 LLM 推理逻辑** ⇒ 不 import ``harness``。"""
    模块名 = _导入(入口路径)

    assert not any("harness" in 名称 for 名称 in 模块名), 模块名


def test_进程入口不导入LangGraph() -> None:
    """组合层读 Checkpointer 走**受控适配**，不直接 import 上游包。

    守卫规则十二约束的是 ``runtime/``；组合层允许 import 上游**实现**，
    但必须经 ``infrastructure/database/checkpointer.py`` 这一唯一归属
    —— 因此进程入口**不直接** import ``langgraph``。
    """
    模块名 = _导入(入口路径)

    assert not any(名称.startswith("langgraph") for 名称 in 模块名), 模块名


def test_进程入口内嵌投递器() -> None:
    """**内嵌 Outbox 投递器** —— 恢复能力不能只活在 Agent Worker 里。

    ADR-0044 D18 的自指问题：投递器只住在 Agent Worker 时，
    Agent Worker 全挂 ⇒ 恢复请求事件永远投不出去。
    """
    源码 = 入口路径.read_text(encoding="utf-8")

    assert "OutboxPublisher(" in 源码
    assert "publisher.run(stop=stop)" in 源码


def test_进程入口不实现判定() -> None:
    """Maintenance Worker **不做判定** —— 判定是 Scheduler 的事。"""
    模块名 = _导入(入口路径)

    assert not any("runtime.recovery.scan" in 名称 for 名称 in 模块名), 模块名


def test_进程入口接线了引用补登记() -> None:
    """Checkpoint 引用补登记**真的接线**了 —— 不是「传 ``None`` 的死代码」。

    ``register_reference`` 会校验 Run **存在且属于该 Task** ⇒ 必须传
    ``CheckpointCoordinator`` 与会话仓储（反查 ``thread_id``）。
    """
    源码 = 入口路径.read_text(encoding="utf-8")

    assert "checkpoint_coordinator=CheckpointCoordinator(" in 源码
    assert "sessions=SessionRepository()" in 源码
    assert "checkpoint_coordinator=None" not in 源码


def test_进程入口注入了事件出口() -> None:
    """恢复动作**发事件使其可观测**（ADR-0044 D16）——
    编排器与缺口检测器都要拿到 ``EventPort``。"""
    源码 = 入口路径.read_text(encoding="utf-8")

    assert "events=event_port" in 源码
    assert "detector=GapDetector(events=event_port)" in 源码


def test_进程入口用基础设施层的读法() -> None:
    """Checkpoint 的读法**只有一处**（基础设施层）——
    组合层不做「第二份实现」。"""
    源码 = 入口路径.read_text(encoding="utf-8")

    assert "read_latest_checkpoint(self._handle, thread_id=thread_id)" in 源码
    assert "aget_tuple" not in 源码


# --------------------------------------------------------------------------------------
# 拓扑
# --------------------------------------------------------------------------------------


def test_拓扑用配置项而非硬编码队列名() -> None:
    """队列名**来自配置**（部署形态归配置）—— 不硬编码在代码里。"""
    源码 = 拓扑路径.read_text(encoding="utf-8")
    字面量 = _字符串字面量(拓扑路径)

    assert "settings.maintenance_queue" in 源码
    assert "settings.maintenance_dead_letter_queue" in 源码
    assert "ea.maintenance.tasks" not in 字面量


def test_拓扑复用既有交换机() -> None:
    """交换机**复用** ``ea.events`` —— 同一份事件流靠路由键分流。"""
    源码 = 拓扑路径.read_text(encoding="utf-8")
    字面量 = _字符串字面量(拓扑路径)

    assert "settings.rabbitmq_exchange" in 源码
    assert "ea.events" not in 字面量


def test_拓扑模块零AioPikaImport() -> None:
    """架构守卫规则五（SDK 归属唯一）—— 拓扑模块不 import ``aio_pika``。"""
    模块名 = _导入(拓扑路径)

    assert not any("aio_pika" in 名称 for 名称 in 模块名), 模块名


def test_AgentWorker也声明维护拓扑() -> None:
    """Agent Worker **也**声明维护拓扑 —— 声明是**幂等**的。

    **为什么必须两处都声明** —— 维护队列若**只在** Maintenance Worker
    存活时存在，则 Agent Worker 全挂 ⇒ 维护队列消失 ⇒ 恢复请求事件
    **不可路由** ⇒ 投递直接失败（恢复能力恰恰在最需要时失效）。

    **为什么不会打架** —— RabbitMQ 的队列声明是幂等的，
    同一份拓扑声明多次不报错（见
    ``tests/integration/rabbitmq/test_maintenance_topology.py``）。
    """
    源码 = (
        Path(__file__).resolve().parents[2] / "apps" / "agent_worker" / "main.py"
    ).read_text(encoding="utf-8")

    assert "declare_maintenance_topology(" in 源码
