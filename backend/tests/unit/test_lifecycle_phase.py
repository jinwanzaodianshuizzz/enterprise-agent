"""进程阶段状态机的单元测试。

（Phase 0.7-01 · EA-0701-T02）

覆盖验收标准：A2（阶段取值）、A5（未完成初始化 → 503）所依赖的
阶段语义，以及「阶段不回退」「非法迁移不改变状态」这两条纪律。
"""

from __future__ import annotations

import pytest

from enterprise_agent.infrastructure.lifecycle import ProcessPhase, ProcessPhaseTracker

pytestmark = [pytest.mark.unit, pytest.mark.contract]

def _当前阶段(阶段: ProcessPhaseTracker) -> ProcessPhase:
    """读取当前阶段 —— 经函数返回以避免 mypy 的字面量收窄。

    直接断言 ``阶段.phase is ProcessPhase.X`` 时，mypy 会把属性表达式
    收窄成 ``Literal[...]``，后续断言不同字面量时会被判为
    「恒不重叠」的类型错误 —— 那是类型检查器的收窄副作用，不是行为缺陷。
    """
    return 阶段.phase


def test_初始阶段为初始化中() -> None:
    """阶段持有者一创建就是 ``INITIALIZING`` —— 应用已存在但尚未装配完成。"""
    assert ProcessPhaseTracker().phase is ProcessPhase.INITIALIZING


def test_阶段按状态机推进() -> None:
    """合法路径：初始化中 → 就绪 → 关闭中 → 已关闭。"""
    阶段 = ProcessPhaseTracker()

    assert 阶段.advance(ProcessPhase.SERVING) is True
    assert _当前阶段(阶段) is ProcessPhase.SERVING

    assert 阶段.advance(ProcessPhase.DRAINING) is True
    assert _当前阶段(阶段) is ProcessPhase.DRAINING

    assert 阶段.advance(ProcessPhase.STOPPED) is True
    assert _当前阶段(阶段) is ProcessPhase.STOPPED


def test_启动失败进入失败态() -> None:
    """启动期失败 → ``FAILED``（规格 §7.1 / §7.4）。"""
    阶段 = ProcessPhaseTracker()

    assert 阶段.mark_failed() is True
    assert _当前阶段(阶段) is ProcessPhase.FAILED


def test_已关闭后推进到就绪不改变状态() -> None:
    """非法迁移**不改变状态** —— 阶段不回退，也不抛异常。

    「已释放资源却又开始提供服务」是**缺陷**而不是部署形态；
    让它把进程搞崩比让它停在原位更糟。
    """
    阶段 = ProcessPhaseTracker()
    阶段.advance(ProcessPhase.SERVING)
    阶段.advance(ProcessPhase.DRAINING)
    阶段.advance(ProcessPhase.STOPPED)

    assert 阶段.advance(ProcessPhase.SERVING) is False
    assert _当前阶段(阶段) is ProcessPhase.STOPPED


def test_推进到当前阶段是空操作() -> None:
    """推进到当前阶段返回 ``False`` 且状态不变（幂等）。"""
    阶段 = ProcessPhaseTracker()

    assert 阶段.advance(ProcessPhase.INITIALIZING) is False
    assert _当前阶段(阶段) is ProcessPhase.INITIALIZING


def test_失败态不能推进到就绪() -> None:
    """``FAILED`` 是终态 —— 启动失败后不允许「复活」成就绪。"""
    阶段 = ProcessPhaseTracker()
    阶段.mark_failed()

    assert 阶段.advance(ProcessPhase.SERVING) is False
    assert _当前阶段(阶段) is ProcessPhase.FAILED


def test_阶段持有者之间互不影响() -> None:
    """阶段是**实例级**状态 —— 两个持有者互不污染。"""
    甲 = ProcessPhaseTracker()
    乙 = ProcessPhaseTracker()

    甲.advance(ProcessPhase.SERVING)

    assert _当前阶段(甲) is ProcessPhase.SERVING
    assert _当前阶段(乙) is ProcessPhase.INITIALIZING


def test_阶段取值是大写字符串() -> None:
    """阶段值会出现在 HTTP 响应体里 —— 取值必须与规格 §4.3 的示例一致。"""
    assert ProcessPhase.SERVING == "SERVING"
    assert ProcessPhase.INITIALIZING == "INITIALIZING"
    assert ProcessPhase.DRAINING == "DRAINING"
    assert ProcessPhase.STOPPED == "STOPPED"
    assert ProcessPhase.FAILED == "FAILED"
