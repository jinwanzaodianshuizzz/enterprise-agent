"""Scheduler 进程的装配与护栏单元测试（Phase 2.0d · 切片 D · EA-2D0-T08）。

覆盖：

1. **``SCHEDULER`` 角色的资源集合 = Database only** —— **不含** RabbitMQ /
   Redis（MQ 抖动不停摆判定，ADR-0044 D19）；
2. **角色先登记后使用** —— 未登记角色仍被拒绝；
3. **进程入口不直读环境变量**（守卫规则七）—— 一律经 ``Settings``；
4. **进程入口不 import MQ 适配器** —— Scheduler **不直连 MQ**；
5. **判定只读** —— Scheduler 进程里**没有**对 Task / Run 状态的写操作。

**判定与执行的真实行为**由
``tests/integration/database/test_recovery_scan.py`` 承担。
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

#: Scheduler 进程入口的源码路径。
入口路径 = (
    Path(__file__).resolve().parents[2] / "apps" / "scheduler" / "main.py"
)


def _配置() -> Settings:
    return settings.build_app_settings()


# --------------------------------------------------------------------------------------
# 资源集合
# --------------------------------------------------------------------------------------


def test_SCHEDULER角色资源集合只有数据库() -> None:
    """``SCHEDULER`` 的资源集合**恰为** Database。

    **不建 RabbitMQ 客户端** —— Scheduler **不直连 MQ** ⇒ MQ 抖动不停摆判定。
    """
    资源集合 = build_resources(ProcessRole.SCHEDULER, _配置())

    assert [type(资源).__name__ for 资源 in 资源集合] == ["DatabaseResource"]


def test_SCHEDULER角色按字符串也能取到() -> None:
    """接受等值字符串 —— 与既有角色的口径一致。"""
    资源集合 = build_resources("scheduler", _配置())

    assert len(资源集合) == 1


def test_MAINTENANCE角色资源集合是数据库加MQ() -> None:
    """``MAINTENANCE`` 的资源集合 = **Database + RabbitMQ**（**不含** Redis）。"""
    资源集合 = build_resources(ProcessRole.MAINTENANCE, _配置())

    assert [type(资源).__name__ for 资源 in 资源集合] == [
        "DatabaseResource",
        "RabbitMQResource",
    ]


def test_未登记角色仍被拒绝() -> None:
    """未登记的角色**直接拒绝** —— 不猜资源集合。"""
    with pytest.raises(ValueError):
        build_resources("不存在的角色", _配置())


# --------------------------------------------------------------------------------------
# 进程入口的边界
# --------------------------------------------------------------------------------------


def _入口源码() -> str:
    return 入口路径.read_text(encoding="utf-8")


def _入口导入() -> list[str]:
    树 = ast.parse(_入口源码())
    模块名: list[str] = []
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Import):
            模块名.extend(别名.name for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom):
            assert 节点.module is not None
            模块名.append(节点.module)
    return 模块名


def test_进程入口不直读环境变量() -> None:
    """``apps/`` 下**不得**直读环境变量（守卫规则七）—— 一律经 ``Settings``。"""
    源码 = _入口源码()

    assert "os.environ" not in 源码
    assert "os.getenv" not in 源码


def test_进程入口不导入MQ适配器() -> None:
    """Scheduler **不直连 MQ** ⇒ 不 import RabbitMQ 适配器。"""
    模块名 = _入口导入()

    assert not any("rabbitmq" in 名称 for 名称 in 模块名), 模块名


def test_进程入口不导入Harness() -> None:
    """Scheduler **不参与 LLM 推理逻辑** ⇒ 不 import ``harness``。"""
    模块名 = _入口导入()

    assert not any("harness" in 名称 for 名称 in 模块名), 模块名


def test_进程入口无状态写操作() -> None:
    """Scheduler **不改状态** ⇒ 源码里没有对 Task / Run 的写操作。"""
    树 = ast.parse(_入口源码())
    违规: list[str] = []

    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Call):
            函数 = 节点.func
            名 = (
                函数.attr
                if isinstance(函数, ast.Attribute)
                else getattr(函数, "id", "")
            )
            if 名 in {"update", "insert", "delete"}:
                违规.append(名)

    assert 违规 == [], f"Scheduler 里出现了状态写操作：{违规}"
