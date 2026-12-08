"""Runtime 三个 Manager 的**源码级契约**单元测试
（Phase 2.0A · EA-2A0-T06 · 规格 §9.1 / §9.3 / §10）。

覆盖票据 §6 的前三组单元测试要求：

1. **方法集与规格 §9.1 一致** —— 三个 Manager 的 public async 方法**恰好**
   是规格列出的那些，**一个不多一个不少**（含参数名与默认值抽查）；
2. **Manager 源码无 ``begin`` / ``commit`` / ``rollback`` 调用** ——
   Manager **不开事务**，事务边界由调用方划定（规格 §9.3）；
3. **只有生产者侧写 Outbox** —— ``TaskManager`` **必须**引用 Outbox 模块
   （切片 B · EA-2B0-T11 之后修订）；``SessionManager`` / ``RunManager``
   **不得**引用（规格 §9.1 / ADR-0029 §D4）。

另加两条同源守护：Manager **零** ``harness`` / ``application`` 依赖
（依赖方向单向），以及**状态推进必须经状态机校验**（规格 §7.5 / D3）。

**为什么用 AST 而不是文本 grep** —— 与既有架构守卫
（``tests/unit/test_architecture_imports.py``）同一判定风格：文本扫描会
命中注释与文档字符串（本仓库注释全是中文，经常正当地提到 ``commit``），
把正当说明判成违规，守卫就会被绕开或被人为放宽。

**``begin_nested`` 是例外、且是刻意保留的** —— ``ensure_run`` 的
「插入 → 撞唯一约束 → 再查一次」必须把 INSERT 放进 **SAVEPOINT**
（``session.begin_nested()``）：PostgreSQL 里唯一索引冲突会让**整个
事务**进入 failed 状态，不回滚到 SAVEPOINT 就无法在同一次调用里继续
「再查一次」。SAVEPOINT **不改变事务边界**（提交 / 回滚仍由调用方决定），
与 ``begin()`` 语义不同 —— 故本守护按**方法名精确匹配**放行
``begin_nested``，但拒绝 ``begin`` / ``commit`` / ``rollback``。
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from typing import Any, get_type_hints

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from enterprise_agent.runtime.checkpoint.coordinator import CheckpointCoordinator
from enterprise_agent.runtime.messaging.contracts import TaskDispatchMessage
from enterprise_agent.runtime.run.manager import RunManager
from enterprise_agent.runtime.session.manager import SessionManager
from enterprise_agent.runtime.task.manager import TaskManager

from .._support.imports import 收集导入

pytestmark = pytest.mark.unit

#: 规格 §9.1 的方法集 —— **抄本**（不 import 任何实现来生成期望）。
#:
#: ``SessionManager`` 的四个 Phase 1.2 方法（``find_visible`` /
#: ``list_visible`` / ``count_visible`` / ``touch``）来自
#: [ADR-0039](../../../docs/adr/0039-phase-1.2-session-persistence-and-message-persistence.md)
#: D2 —— 该 ADR 已把 Phase 2.0a 规格 §9.1 的表格同步更新。
期望方法集: dict[type[Any], set[str]] = {
    SessionManager: {
        "create_session",
        "find_by_thread_id",
        "acquire_session_lock",
        "renew_session_lock",
        "release_session_lock",
        # —— Phase 1.2（ADR-0039 D2）增补：会话列表与归属校验 ——
        "find_visible",
        "list_visible",
        "count_visible",
        "touch",
    },
    TaskManager: {
        "create_task",
        "list_by_session",
        "claim_task",
        "transition_task",
        # —— Phase 2.0c 切片 C 增补：请求取消（EA-2C0-T06）——
        # 「Task 状态推进是 Runtime 的职责」（基线 §2.5）——
        # 接入层只表达「请求取消」，不自己拼状态机。
        # 票面 T06 2.3 指定该逻辑落 ``runtime/task/manager.py``。
        "request_cancel",
        # —— Phase 2.0d 切片 D 增补：恢复链路的两个语义封装（EA-2D0-T05）——
        # 「置 ``RETRYING``」与「重排队」——之下仍是 ``transition_task``，
        # 状态推进**只经状态机校验**这一条不许破。
        "mark_retrying",
        "requeue",
    },
    RunManager: {
        "ensure_run",
        "list_by_task",
        "transition_run",
        "mark_lost",
        # —— Phase 2.0d 切片 D 增补：取该 Task 的最大 attempt（EA-2D0-T05）——
        # 新 attempt 与恢复上限**共用**它（``agent_run.attempt`` 是事实来源）。
        "max_attempt",
    },
}

#: 三个 Manager 的源码文件。
管理器源码: list[Path] = [
    Path(inspect.getfile(SessionManager)),
    Path(inspect.getfile(TaskManager)),
    Path(inspect.getfile(RunManager)),
]

#: Manager **不得**调用的事务控制方法 —— 精确方法名匹配。
#:
#: ``begin_nested`` **不在此列** —— 它是 SAVEPOINT，不改变事务边界
#: （模块 docstring 有详细说明）。
禁止的事务方法 = frozenset({"begin", "commit", "rollback"})

#: Manager **不得**依赖的上层包（依赖方向单向：Runtime 不反向依赖
#: Harness / Application）。
禁止依赖的顶层包 = frozenset({"harness", "application"})


def _公开异步方法(类: type[Any]) -> set[str]:
    """返回该类**自己定义**的 public 协程方法名集合。

    只取 ``类.__dict__`` —— 不含继承来的方法，也不含下划线开头的
    私有辅助（``_xxx`` 是实现细节，不属对外方法集）。
    """
    return {
        名字
        for 名字, 值 in vars(类).items()
        if not 名字.startswith("_")
        and inspect.iscoroutinefunction(值)
    }


def _方法源码(类: type[Any], 方法名: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    """返回指定方法的 AST 节点（用于逐方法断言）。"""
    节点 = vars(类)[方法名]
    源码 = inspect.getsource(节点)
    树 = ast.parse(inspect.cleandoc(源码))
    函数 = next(
        子
        for 子 in ast.walk(树)
        if isinstance(子, (ast.FunctionDef, ast.AsyncFunctionDef))
    )
    assert isinstance(函数, (ast.FunctionDef, ast.AsyncFunctionDef))
    return 函数


def _调用的方法名(节点: ast.AST) -> list[str]:
    """收集该 AST 节点内的全部被调用名。

    **两种形态都要收** —— ``obj.method(...)``（属性调用）与
    ``func(...)``（模块级函数直接调用）。状态机的断言函数
    ``assert_task_transition`` 是**从模块 import 后直接调用**的
    （``Name`` 形态），只收属性调用会漏检它。
    """
    名称: list[str] = []
    for 子 in ast.walk(节点):
        if not isinstance(子, ast.Call):
            continue
        if isinstance(子.func, ast.Attribute):
            名称.append(子.func.attr)
        elif isinstance(子.func, ast.Name):
            名称.append(子.func.id)
    return 名称


# --------------------------------------------------------------------------------------
# 组 1 · 方法集与规格 §9.1 一致
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("类", list(期望方法集))
def test_方法集与规格逐条一致(类: type[Any]) -> None:
    """三个 Manager 的 public async 方法**恰好**等于规格 §9.1 的清单。"""
    实际 = _公开异步方法(类)

    assert 实际 == 期望方法集[类], (
        f"{类.__name__} 的方法集与规格 §9.1 不一致；"
        f"多出：{sorted(实际 - 期望方法集[类])}，缺少：{sorted(期望方法集[类] - 实际)}"
    )


@pytest.mark.parametrize("类", list(期望方法集))
def test_每个方法都是协程且有文档(类: type[Any]) -> None:
    """每个 public 方法都是协程（Manager 是编排层，不是同步工具函数）。"""
    for 名字 in _公开异步方法(类):
        方法 = getattr(类, 名字)
        assert inspect.iscoroutinefunction(方法), f"{类.__name__}.{名字} 不是协程"
        assert (方法.__doc__ or "").strip(), f"{类.__name__}.{名字} 缺少 docstring"


def test_ensure_run的签名含幂等所需参数() -> None:
    """``ensure_run`` 的签名覆盖 ``(task_id, attempt)`` —— 幂等键的两半。

    规格 §10.2：``(task_id, attempt)`` 唯一约束是幂等的支点。
    """
    参数 = inspect.signature(RunManager.ensure_run).parameters

    assert "task_id" in 参数
    assert "attempt" in 参数
    assert 参数["attempt"].default is inspect.Parameter.empty, (
        "attempt 必须显式传入 —— 它是幂等键的一部分，不能有默认值"
    )


def test_create_task预留了幂等键与消息契约参数位() -> None:
    """``create_task`` 的**业务幂等键**与**消息契约**两个参数位。

    **幂等键已实现**（ADR-0035）—— 作用域 ``(tenant_id, idempotency_key)``，
    命中返回既有 Task，跨会话复用报冲突；实现细节见
    ``tests/unit/test_task_idempotency.py``。

    **消息契约已填充**（切片 B · EA-2B0-T11）—— 参数类型是契约模型本身
    （不再是裸 dict），且由 ``create_task`` **同事务**登记 Outbox 事件；
    实现细节见 ``tests/unit/test_task_outbox_producer.py``。
    """
    参数 = inspect.signature(TaskManager.create_task).parameters

    assert "idempotency_key" in 参数, "缺少 Task 业务幂等键参数位"
    assert 参数["idempotency_key"].default is None, "幂等键参数默认值必须是 None"
    assert "message_contract" in 参数, "缺少消息契约预留位"
    assert 参数["message_contract"].default is None, "消息契约预留位默认值必须是 None"
    注解 = get_type_hints(TaskManager.create_task)
    assert 注解["message_contract"] == TaskDispatchMessage | None, (
        "消息契约参数的类型必须是契约模型（不是裸 dict）"
    )


def test_transition方法的返回类型注解存在() -> None:
    """``transition_*`` 必须有返回类型注解 —— 状态推进的结果是领域值对象。"""
    for 类, 名字 in (
        (TaskManager, "transition_task"),
        (RunManager, "transition_run"),
        (RunManager, "mark_lost"),
    ):
        注解 = get_type_hints(getattr(类, 名字))
        assert "return" in 注解, f"{类.__name__}.{名字} 缺少返回类型注解"


# --------------------------------------------------------------------------------------
# 组 2 · Manager 不开事务（规格 §9.3）
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("路径", 管理器源码, ids=lambda p: p.name)
def test_Manager源码无事务控制调用(路径: Path) -> None:
    """Manager 源码**不得**出现 ``begin()`` / ``commit()`` / ``rollback()``。

    **为什么是硬约束** —— 基线 §14.1 要求 **Outbox 写入与业务状态更新
    在同一事务内**。若 ``TaskManager.create_task`` 自己 ``begin`` /
    ``commit``，调用方就无法把 Outbox 写纳入同一事务，Outbox Pattern 的
    原子性直接失效（规格 §9.3）。
    """
    源码 = 路径.read_text(encoding="utf-8")
    树 = ast.parse(源码)

    命中: list[str] = []
    for 节点 in ast.walk(树):
        if not isinstance(节点, ast.Call) or not isinstance(节点.func, ast.Attribute):
            continue
        if 节点.func.attr in 禁止的事务方法:
            命中.append(f"{节点.func.attr}()（行 {节点.lineno}）")

    assert not 命中, (
        f"{路径.name} 不得调用事务控制方法 {sorted(禁止的事务方法)}"
        f" —— Manager 不开事务，事务边界由调用方划定（规格 §9.3）；命中：{命中}"
    )


def test_事务控制方法名不出现在Manager源码的调用里() -> None:
    """补充守护：``commit`` / ``rollback`` 两个名字**完全不出现**在调用中。

    ``begin_nested`` 允许（SAVEPOINT，详见模块 docstring），但
    ``commit`` / ``rollback`` 一律禁止 —— 它们是**真正**改变事务边界的方法。
    """
    for 路径 in 管理器源码:
        树 = ast.parse(路径.read_text(encoding="utf-8"))
        命中 = [
            节点.func.attr
            for 节点 in ast.walk(树)
            if isinstance(节点, ast.Call)
            and isinstance(节点.func, ast.Attribute)
            and 节点.func.attr in {"commit", "rollback"}
        ]
        assert not 命中, f"{路径.name} 不得调用 {sorted(set(命中))}"


# --------------------------------------------------------------------------------------
# 组 3 · 只有生产者侧写 Outbox（切片 B · EA-2B0-T11 之后修订）
# --------------------------------------------------------------------------------------

#: **不得**写 Outbox 的 Manager —— 会话锁与运行实例都不是「业务事实已发生」
#: 的产生点（规格 §9.1 / ADR-0029 §D4）。
非生产者Manager源码: list[Path] = [
    Path(inspect.getfile(SessionManager)),
    Path(inspect.getfile(RunManager)),
]


@pytest.mark.parametrize("路径", 非生产者Manager源码, ids=lambda p: p.name)
def test_非生产者Manager源码无Outbox引用(路径: Path) -> None:
    """``SessionManager`` / ``RunManager`` **不得**引用 Outbox。

    这两个 Manager 管的是**执行资源**（会话锁、运行实例），不是
    「业务事实已发生」——它们不产生业务事件。

    ⚠️ **本组原为「三个 Manager 都不得写 Outbox」** ——
    该约束是切片 A 期间的**暂态**（消息契约属切片 B 的裁决项）；
    切片 B 的裁决 **D14** 把生产者侧落到了 ``TaskManager``，
    约束因此收窄为「**只有生产者侧**写 Outbox」。
    """
    # **AST 判定而非文本 grep** —— 文本扫描会命中 docstring 里对
    # Outbox 的**解释性引用**（本模块 docstring 恰恰要说明「为什么
    # 不写 Outbox」），那是正当说明，不是违规。
    # 项目测试规范明写：「禁止简单文本 grep —— 会误判注释里的 import、
    # 字符串字面量里的模块名」。
    违规: list[str] = []
    for 记录 in 收集导入(路径.read_text(encoding="utf-8")):
        模块 = 记录.模块名
        if "outbox" in 模块.lower() or "Outbox" in 模块:
            违规.append(模块)

    assert not 违规, (
        f"{路径.name} 不得 import Outbox 相关模块 —— "
        f"只有生产者侧（TaskManager）写 Outbox；实际：{sorted(set(违规))}"
    )


def test_TaskManager确实引用Outbox模块() -> None:
    """生产者侧**必须**引用 Outbox 模块。

    **正向断言** —— 上一条是「不许写」的反向守护，这条是「必须写」：
    没有它，有人为了让某个守护变绿而把 Outbox 引用从 ``TaskManager``
    里删掉时，测试**不会**变红。
    """
    模块集 = [
        记录.模块名
        for 记录 in 收集导入(
            Path(inspect.getfile(TaskManager)).read_text(encoding="utf-8")
        )
    ]
    assert any("outbox" in 模块.lower() for 模块 in 模块集), (
        "TaskManager 必须引用 Outbox 模块 —— 它是生产者侧（裁决 D14）"
    )


# --------------------------------------------------------------------------------------
# 组 4 · 依赖方向与状态机收口
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("路径", 管理器源码, ids=lambda p: p.name)
def test_Manager不依赖harness与application(路径: Path) -> None:
    """``runtime/`` **零** ``import harness``；也不反向依赖 ``application``。

    CLAUDE.md §3 / §5.9：Runtime 与 Harness 之间只经 ``runtime/ports/``
    单向交互。Manager 若 import Harness，依赖方向就反了。
    """
    树 = ast.parse(路径.read_text(encoding="utf-8"))

    违规: list[str] = []
    for 节点 in ast.walk(树):
        模块: str | None = None
        if isinstance(节点, ast.Import):
            模块 = 节点.names[0].name
        elif isinstance(节点, ast.ImportFrom) and 节点.level == 0:
            模块 = 节点.module
        if 模块 is None:
            continue
        顶层 = 模块.split(".", 1)[0]
        if 顶层 in 禁止依赖的顶层包:
            违规.append(模块)

    assert not 违规, f"{路径.name} 不得依赖 {sorted(set(违规))}"


def test_transition_task经状态机校验() -> None:
    """``transition_task`` 必须调用 ``assert_task_transition``（规格 §7.5 / D3）。

    状态合法性是 Runtime 的**唯一收口点** —— 不在 Manager 收口，
    每个调用点就得自己重新判断「这个迁移合法吗」（规格 §7.1）。
    """
    调用 = _调用的方法名(_方法源码(TaskManager, "transition_task"))

    assert "assert_task_transition" in 调用, (
        "transition_task 必须经状态机校验合法前驱 —— "
        f"实际调用：{sorted(set(调用))}"
    )


@pytest.mark.parametrize("方法名", ["transition_run", "mark_lost"])
def test_transition_run与mark_lost经状态机校验(方法名: str) -> None:
    """``transition_run`` / ``mark_lost`` 必须**经状态机校验**合法前驱。

    **两种合法形态** —— 直接调用 ``assert_run_transition``，
    或委托给一个**自身经状态机校验**的方法：

    * ``transition_run`` 直接调用状态机；
    * ``mark_lost`` 委托给 ``transition_run`` —— **去重**而非复制校验逻辑
      （规则一旦有两份实现就会漂移）。

    **但不能两者都没有** —— 那意味着 ``mark_lost`` 绕过了状态机，
    「``PENDING → LOST`` 之外的非法迁移也能被写成 LOST」。

    本用例验证的是「校验链**可达**」，而不是「必须自己调」——
    断言的是行为约束，不是实现细节。
    """
    调用 = _调用的方法名(_方法源码(RunManager, 方法名))

    if "assert_run_transition" in 调用:
        return  # 直接校验 —— 满足

    # 委托形态：被委托的方法自身必须经状态机校验（否则等于绕过）。
    委托目标 = [名 for 名 in 调用 if 名 in {"transition_run", "mark_lost"}]
    assert 委托目标, (
        f"{方法名} 既未直接调用 assert_run_transition，也未委托给经状态机校验的方法"
        f" —— 实际调用：{sorted(set(调用))}"
    )
    for 目标 in 委托目标:
        目标调用 = _调用的方法名(_方法源码(RunManager, 目标))
        assert "assert_run_transition" in 目标调用, (
            f"{方法名} 委托给了 {目标}，但 {目标} 自身未经状态机校验"
            f" —— 等于绕过了状态机；{目标} 的实际调用：{sorted(set(目标调用))}"
        )


def test_mark_lost的目标状态是LOST() -> None:
    """``mark_lost`` 的语义是「→ LOST」，不得是别的终态。"""
    源码 = inspect.getsource(RunManager.mark_lost)

    assert "LOST" in 源码, "mark_lost 必须把 Run 推进到 LOST"


# --------------------------------------------------------------------------------------
# 组 5 · 装配入口（票据 §5「装配」）
# --------------------------------------------------------------------------------------


def test_装配入口产出四个组件() -> None:
    """``apps/assembly.py`` 的 Runtime 装配入口产出**四个**组件。

    三个 Manager + ``CheckpointCoordinator``（规格 §9.4 / 验收 A22）。
    协调器持有的是**会话作用域**而非会话 —— 装配本身不建连。
    """
    from apps.assembly import RuntimeComponents, assemble_runtime_components

    组件 = assemble_runtime_components(async_sessionmaker())

    assert isinstance(组件, RuntimeComponents)
    assert isinstance(组件.session_manager, SessionManager)
    assert isinstance(组件.task_manager, TaskManager)
    assert isinstance(组件.run_manager, RunManager)
    assert isinstance(组件.checkpoint_coordinator, CheckpointCoordinator)
