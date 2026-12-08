"""组合层的**归属与去重**守卫单元测试
（Phase 2.0d · 切片 D · EA-2D0-T09 的代码审查修补）。

覆盖两条**架构性**纪律（都是「放错地方 / 复制两份」类缺陷的护栏）：

1. **共享适配器在组合层根** —— ``RabbitMQMessagePort`` 被 Agent Worker
   与 Maintenance Worker **共用** ⇒ 它**不属于**任何一个进程目录；
2. **停机语义只有一处** —— 三个进程入口**不得**各自实现一份
   ``_install_signal_handlers``（三份逐字相同的实现 = 三个独立的
   修改点 ⇒ 某个进程的停机行为会与其余两个不一致）。

**为什么是守卫而不是普通用例** —— 这两条都不是「行为对不对」，
而是「**该放在哪 / 有没有复制**」——只有静态判定能守住。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

#: 组合层根目录。
组合层 = Path(__file__).resolve().parents[2] / "apps"

#: 三个已有进程入口的 ``main.py``。
进程入口 = (
    组合层 / "agent_worker" / "main.py",
    组合层 / "scheduler" / "main.py",
    组合层 / "maintenance_worker" / "main.py",
)


def _导入(路径: Path) -> list[str]:
    """返回模块 import 的模块名列表。"""
    树 = ast.parse(路径.read_text(encoding="utf-8"))
    模块名: list[str] = []
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Import):
            模块名.extend(别名.name for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom):
            assert 节点.module is not None
            模块名.append(节点.module)
    return 模块名


def _函数名(路径: Path) -> set[str]:
    """返回模块里定义的函数名集合。"""
    树 = ast.parse(路径.read_text(encoding="utf-8"))
    return {
        节点.name
        for 节点 in ast.walk(树)
        if isinstance(节点, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


# --------------------------------------------------------------------------------------
# 共享适配器的归属
# --------------------------------------------------------------------------------------


def test_消息适配器在组合层根() -> None:
    """``RabbitMQMessagePort`` 住在**组合层根**（``apps/messaging.py``）。

    **为什么不在某个进程目录下** —— 它被两个进程共用；
    放在其中一个的目录下 ⇒ 另一个进程变成「借用别人的私有模块」。
    """
    assert (组合层 / "messaging.py").is_file()


def test_没有进程私有的消息适配器副本() -> None:
    """**没有**进程目录下的 ``messaging.py`` 副本 —— 只有一份实现。

    **确认 / 拒绝语义只有一处** —— 两份实现必然分叉，
    而「消息被确认了但活没干完」这类缺陷**只在一半的进程里出现**。
    """
    副本 = sorted(
        路径.relative_to(组合层).as_posix()
        for 路径 in 组合层.glob("*/messaging.py")
    )

    assert 副本 == [], f"存在进程私有的消息适配器副本：{副本}"


@pytest.mark.parametrize("入口", 进程入口, ids=lambda p: p.parent.name)
def test_进程入口不自定义消息适配器(入口: Path) -> None:
    """进程入口**不**自己实现消息端口（只做装配）。"""
    assert "RabbitMQMessagePort" not in _函数名(入口)


# --------------------------------------------------------------------------------------
# 停机语义唯一
# --------------------------------------------------------------------------------------


def test_共享的信号处理实现存在() -> None:
    """共享实现住在 ``apps/lifecycle.py``。"""
    assert (组合层 / "lifecycle.py").is_file()


@pytest.mark.parametrize("入口", 进程入口, ids=lambda p: p.parent.name)
def test_进程入口不重复实现信号处理(入口: Path) -> None:
    """进程入口**不**自带一份 ``_install_signal_handlers``。"""
    assert "_install_signal_handlers" not in _函数名(入口)


@pytest.mark.parametrize("入口", 进程入口, ids=lambda p: p.parent.name)
def test_进程入口使用共享的信号处理(入口: Path) -> None:
    """进程入口**确实**调用共享实现（不是「抽出来了但没人用」）。"""
    源码 = 入口.read_text(encoding="utf-8")
    断言 = "from ..lifecycle import install_signal_handlers"

    assert 断言 in 源码, f"{入口.name} 没接共享的信号处理"
    assert "install_signal_handlers(stop)" in 源码


@pytest.mark.parametrize("入口", 进程入口, ids=lambda p: p.parent.name)
def test_进程入口不直接导入signal模块(入口: Path) -> None:
    """进程入口**不**自己 ``import signal`` —— 信号语义在共享实现里。"""
    assert "signal" not in _导入(入口)
