"""Checkpoint 引用的受控入口（Phase 2.0A · EA-2A0-T08 · 规格 §13）。

**这个组件是什么** —— 把「Run ↔ Checkpoint 引用」这件事收进一个受控组件：
调用方（Harness 经 ``CheckpointRefPort``）**不直接摸**
``runtime.execution_checkpoint_ref``，而是经这里登记与查询。

**它只做三件事**（规格 §13.3）：

1. **DTO ↔ Record 的转换收在一处** —— ports 层的 ``CheckpointRefInfo``
   与 Runtime 内部的 ``CheckpointRefRecord`` 之间的映射只存在于本模块，
   仓储形状演进时不会外溢到 Harness；
2. **校验引用指向本会话、本任务** —— ``thread_id`` 必须与
   ``agent_session.thread_id`` 一致（链路：
   ``task_id → session_id → agent_session.thread_id``，规格 §13.4），
   且 ``run_id`` 必须**属于该 Task**（外键只保证「run 存在」，不保证
   「run 属于这个 task」）；
3. **提供受控入口** —— 租户归属由 ``task_id`` 反查（见下）。

**为什么租户归属由数据反查**（规格 §11.3.1）：``execution_checkpoint_ref``
的 ``tenant_id`` 在 DDL 里是 ``NOT NULL``，而 ``CheckpointRefPort`` 的签名
**不含** ``tenant_id`` —— 这是有意的落位。CLAUDE.md §4 红线 6 要求可信身份
由服务端注入；若租户身份是调用方能填的字段，填错即跨租户写入。由
``task_id`` 反查，租户归属被**钉死在数据本身**，调用方无从干预。
**同理不接受调用方传入 ``session_id``** —— 会话由 Task 行反查。

**本切片不校验 Checkpointer 侧是否真有该 checkpoint** —— 那需要读
Checkpointer 的实际状态，而 Checkpointer 是切片 C 才引入的依赖
（规格 §13.1）。同理**不校验** ``fencing_token``（切片 A 没有 Worker 与
Lease，令牌无生产者；校验随切片 B 的执行权接入落地）。

**不存 Graph State** —— 引用表只记录引用与执行元数据（CLAUDE.md §5.3）；
本模块的 DTO 字段集里**没有任何**承载状态快照的字段。

**会话从哪来** —— Ports 通道**不传数据库 Session**（边界文档 §5.1：
跨层上下文不携带数据库 Session），Harness 手里也没有会话。因此协调器
**自己取会话**：构造时注入两个「会话作用域」（``write_scope`` /
``read_scope``），作用域返回一个异步上下文管理器，产出 ``AsyncSession``。

* **事务边界由注入方决定** —— 组合层用基础设施层的 ``transaction()`` /
  ``read_session()`` 构造作用域；协调器自身**不调用** ``begin`` /
  ``commit`` / ``rollback``（与三个 Manager 同一纪律）。
* **读写分两个作用域** —— 读路径在结构上就没有提交能力
  （ADR-0022 D4：``read_session`` 绝不隐式提交）。
* **SAVEPOINT 例外** —— 协调器只在 ``session.begin_nested()`` 里做**单条
  INSERT**（幂等登记的撞约束读回，见下）；那是**保存点**而不是事务边界，
  外层事务仍由注入方划定（与 ``RunManager.ensure_run`` 同一手法）。

**登记是幂等的**（ADR-0033 D3 修订 · 规格 §10.2 同一手法）——
同一 ``(thread_id, checkpoint_id)`` 重复登记**返回既有行**，不报错：

* **幂等键 = ``(thread_id, checkpoint_id)``** —— 就是表上那条唯一约束，
  **不新增任何列**；
* **两级保护** —— ①**先查**（命中即返回，覆盖绝大多数重试，无异常开销）；
  ②**撞约束读回**（未命中则插入；撞唯一约束说明并发窗口里另一个请求
  刚建过 → 回滚到 SAVEPOINT → 在同一事务里**再查一次**）；
* **SAVEPOINT 是必需的** —— PostgreSQL 撞唯一约束会把整个事务置为
  failed，不回滚到 SAVEPOINT 就无法在同一事务里读回；
* **读回的行必须指向同一个 task** —— 否则那不是幂等重放，
  而是**冲突**（同一 checkpoint 被登记到另一个任务），
  抛 ``CheckpointReferenceError(reason="DUPLICATE_REFERENCE")``；
* **读不回就翻译成领域异常** —— 撞的是**正是那条**唯一约束却读不回
  既有行（并发方在冲突后回滚等），仍不得让裸 ``IntegrityError`` 穿出
  Ports 边界（ADR-0033 D3）；原始异常以 ``from`` 链保留在日志里；
* **别的完整性故障原样抛出** —— 外键违规、NOT NULL 违规等一律翻译会
  **掩盖真实故障**（ADR-0033 D3）；
* **首次写入优先** —— 幂等命中时返回既有行，**不覆盖**已落库的
  ``checkpoint_ns`` / ``checkpoint_metadata``。

**引用与 Run 已解耦**（ADR-0036 D1 / D2）—— 引用行**不含** ``run_id``；
「哪个 Run 用了哪个 checkpoint」由关联表 ``execution_checkpoint_run_ref``
承担。因此：

* **跨 Run 复用同一个 checkpoint id 是允许的** —— 命中既有引用行时
  **补一条关联行**即可，**不是冲突**。恢复流程正是靠它「让新 Run 接着
  旧 Run 的进度继续」；
* **仍然是冲突的** —— 既有引用行的 ``task_id`` 与本次**不同**
  （串了任务）；
* **Run 与 Task 的归属校验保留** —— 解耦的是绑定关系，不是校验
  （``RUN_TASK_MISMATCH`` 照抛）。

**依赖方向** —— 本模块只依赖 Runtime 内部模块与 ``shared/``，**零**
``harness`` import、**零** Checkpointer 依赖（Runtime 不反向依赖 Harness，
CLAUDE.md §3 / §5.9）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.database.orm import unique_constraint_name
from enterprise_agent.infrastructure.database.repository import is_unique_violation
from enterprise_agent.runtime.checkpoint.repository import (
    CheckpointRefRecord,
    CheckpointRefRepository,
    CheckpointRunRefRepository,
)
from enterprise_agent.runtime.ports.checkpoint_port import (
    CheckpointReferenceError,
    CheckpointRefInfo,
)
from enterprise_agent.runtime.run.repository import RunRepository
from enterprise_agent.runtime.scopes import SessionScope
from enterprise_agent.runtime.session.repository import SessionRecord, SessionRepository
from enterprise_agent.runtime.task.repository import TaskRecord, TaskRepository
from enterprise_agent.shared.exceptions import ResourceNotFoundError

__all__ = ["CheckpointCoordinator", "SessionScope"]

#: ``(thread_id, checkpoint_id)`` 的唯一约束名 —— 撞它才算「重复登记」。
#:
#: **由 ORM 的命名函数拼出**，不写死字符串 —— 约束名是 DDL 与 ORM 的共同
#: 事实，改名要两边一起改（ADR-0023 D6 的「约束名逐字对齐」）。
_UNIQUE_CONSTRAINT_NAME = unique_constraint_name(
    "execution_checkpoint_ref", "thread_id", "checkpoint_id"
)

#: ``(checkpoint_ref_id, run_id)`` 的唯一约束名 —— 撞它才算「重复关联」。
_RUN_REF_UNIQUE_CONSTRAINT_NAME = unique_constraint_name(
    "execution_checkpoint_run_ref", "checkpoint_ref_id", "run_id"
)


def _parse_uuid(value: str, field: str) -> uuid.UUID:
    """把 Ports 通道传来的字符串标识符解析为 UUID。

    :param value: 标识符字符串。
    :param field: 字段名 —— 出现在诊断信息里。
    :return: 解析出的 UUID。
    :raises CheckpointReferenceError: 标识符不是合法 UUID。
    """
    try:
        return uuid.UUID(value)
    except (AttributeError, TypeError, ValueError) as exc:
        raise CheckpointReferenceError(
            reason="INVALID_IDENTIFIER",
            message=f"{field} 不是合法的标识符",
            details={"field": field, "value": str(value)},
        ) from exc


def _to_info(record: CheckpointRefRecord, *, run_id: uuid.UUID) -> CheckpointRefInfo:
    """仓储记录 → ports 层视图。

    **逐字段转换收在这一处**（规格 §13.3）—— ports 层不暴露
    ``*Record``，Runtime 内部的记录形状演进时不会外溢到 Harness。

    **``run_id`` 是「本次登记关联到的 Run」**（ADR-0036 D5）——
    解耦之后引用行不再持有 ``run_id``，但视图的字段集**不变**
    （`CLAUDE.md` §5.9 强调 Ports 契约的稳定性）。

    :param record: 仓储记录。
    :param run_id: 本次登记关联到的 Run 标识。
    :return: 引用视图。
    """
    return CheckpointRefInfo(
        id=str(record.id),
        task_id=str(record.task_id),
        run_id=str(run_id),
        thread_id=str(record.thread_id),
        checkpoint_id=record.checkpoint_id,
        checkpoint_ns=record.checkpoint_ns,
        # 复制一份 —— 视图是不可变的，不该与仓储侧共用同一个可变对象。
        metadata=None if record.checkpoint_metadata is None else dict(record.checkpoint_metadata),
    )


class CheckpointCoordinator:
    """Checkpoint 引用协调器 —— 引用维护 + 查询（恢复协调属切片 C）。

    **实现** :class:`~enterprise_agent.runtime.ports.checkpoint_port.CheckpointRefPort`
    —— Harness 经 Ports 通道调用它，Runtime 侧提供实现。

    :param write_scope: 写路径的会话作用域（登记引用）。
    :param read_scope: 读路径的会话作用域（查询引用）；``None`` 时复用
        ``write_scope``。
    :param refs: 引用仓储；``None`` 时自建。
    :param tasks: 任务仓储；``None`` 时自建。
    :param agent_sessions: 会话仓储；``None`` 时自建。
    """

    def __init__(
        self,
        *,
        write_scope: SessionScope,
        read_scope: SessionScope,
        refs: CheckpointRefRepository | None = None,
        run_refs: CheckpointRunRefRepository | None = None,
        tasks: TaskRepository | None = None,
        agent_sessions: SessionRepository | None = None,
        runs: RunRepository | None = None,
    ) -> None:
        """构造协调器（**不建立连接** —— 仓储本身无状态）。

        :param write_scope: 写路径的会话作用域。
        :param read_scope: 读路径的会话作用域 —— **必填**：读路径必须用
            ``read_session`` 构造（结构上没有提交能力，ADR-0022 D4），
            不允许回退到写作用域。
        :param refs: 引用仓储；``None`` 时自建。
        :param run_refs: 引用↔Run 关联仓储；``None`` 时自建（ADR-0036 D1）。
        :param tasks: 任务仓储；``None`` 时自建。
        :param agent_sessions: 会话仓储；``None`` 时自建。
        :param runs: Run 仓储；``None`` 时自建。
        """
        self._write_scope = write_scope
        self._read_scope = read_scope
        self._refs = refs if refs is not None else CheckpointRefRepository()
        self._run_refs = (
            run_refs if run_refs is not None else CheckpointRunRefRepository()
        )
        self._tasks = tasks if tasks is not None else TaskRepository()
        self._agent_sessions = (
            agent_sessions if agent_sessions is not None else SessionRepository()
        )
        self._runs = runs if runs is not None else RunRepository()

    async def register_reference(
        self,
        task_id: str,
        run_id: str,
        thread_id: str,
        checkpoint_id: str,
        checkpoint_ns: str | None,
        metadata: dict[str, Any] | None,
    ) -> CheckpointRefInfo:
        """登记一条 Run ↔ Checkpoint 引用，返回登记后的引用视图。

        **租户归属由 ``task_id`` 反查** —— 调用方**不能**指定租户
        （规格 §11.3.1）。会话与线程的一致性、Run 与 Task 的归属关系
        都在登记前校验（规格 §13.4）。

        **登记是幂等的** —— 同一 ``(thread_id, checkpoint_id)`` 重复登记
        **返回既有行**而不是报错（ADR-0033 D3 修订）：
        幂等键就是表上那条唯一约束，**不新增列**。

        **跨 Run 复用允许**（ADR-0036 D2）—— 引用行不再持有 ``run_id``，
        同一个 checkpoint 被**另一个 Run**（同一 Task）登记时**不冲突**，
        只补一条关联行。这是恢复流程的正常动作。

        :param task_id: 任务标识。
        :param run_id: 执行尝试标识。
        :param thread_id: 与 LangGraph Checkpointer 关联的线程标识。
        :param checkpoint_id: Checkpointer 侧的 checkpoint 标识。
        :param checkpoint_ns: Checkpointer 侧的命名空间（可为空）。
        :param metadata: **执行元数据**（不是状态快照）。
        :return: 登记后的引用视图（``run_id`` 为**本次登记关联到的 Run**）。
        :raises ResourceNotFoundError: 任务、会话或执行尝试不存在。
        :raises CheckpointReferenceError: 标识符非法；或线程与会话不一致；
            或执行尝试不属于该任务；或同一 ``(thread_id, checkpoint_id)``
            已被登记到**另一个任务**。
        """
        task_uuid = _parse_uuid(task_id, "task_id")
        run_uuid = _parse_uuid(run_id, "run_id")
        thread_uuid = _parse_uuid(thread_id, "thread_id")

        async with self._write_scope() as session:
            task = await self._tasks.find_by_id(session, task_uuid)
            if task is None:
                raise ResourceNotFoundError(
                    "任务不存在", details={"task_id": task_id}
                )

            agent_session = await self._agent_sessions.find_by_id(session, task.session_id)
            if agent_session is None:
                raise ResourceNotFoundError(
                    "会话不存在", details={"session_id": str(task.session_id)}
                )

            self._assert_thread_matches(agent_session, thread_uuid, thread_id)

            await self._assert_run_belongs_to_task(session, run_uuid, task)

            record = await self._register_reference(
                session,
                task=task,
                run_uuid=run_uuid,
                thread_uuid=thread_uuid,
                checkpoint_id=checkpoint_id,
                checkpoint_ns=checkpoint_ns,
                metadata=metadata,
            )

        return _to_info(record, run_id=run_uuid)

    async def list_by_run(self, run_id: str) -> Sequence[CheckpointRefInfo]:
        """列出某个 Run 的全部引用（按创建时间排序）。

        **实现改走关联表**（ADR-0036 D6）—— 引用行不再持有 ``run_id``，
        「某个 Run 的引用」= 关联表里该 Run 的关联行所指的那些引用行。

        **实际可用的状态以 Checkpointer 为准**（CLAUDE.md §5.3）——
        本切片只返回引用与执行元数据。

        :param run_id: 执行尝试标识。
        :return: 引用视图序列。
        :raises CheckpointReferenceError: 标识符不是合法 UUID。
        """
        run_uuid = _parse_uuid(run_id, "run_id")

        async with self._read_scope() as session:
            ref_ids = await self._run_refs.list_ref_ids_by_run(session, run_uuid)
            records = await self._refs.list_by_ids(session, ref_ids)

        return [_to_info(record, run_id=run_uuid) for record in records]

    async def find_by_checkpoint(
        self, thread_id: str, checkpoint_id: str
    ) -> CheckpointRefInfo | None:
        """按 ``(thread_id, checkpoint_id)`` 查找引用；不存在时返回 ``None``。

        **注意返回的 ``run_id`` 语义**（ADR-0036 D5）—— 引用行不再持有
        ``run_id``；本方法返回的视图里的 ``run_id`` 是**关联到该引用的
        某一个 Run**（取最早关联的那个），而不是「这条引用属于哪个 Run」。

        :param thread_id: 与 LangGraph Checkpointer 关联的线程标识。
        :param checkpoint_id: Checkpointer 侧的 checkpoint 标识。
        :return: 引用视图；不存在时返回 ``None``。
        :raises CheckpointReferenceError: 标识符不是合法 UUID。
        """
        thread_uuid = _parse_uuid(thread_id, "thread_id")

        async with self._read_scope() as session:
            record = await self._refs.find_by_checkpoint(session, thread_uuid, checkpoint_id)
            if record is None:
                return None
            run_refs = await self._run_refs.list_by_ref(session, record.id)

        if not run_refs:
            # 引用行存在但**没有任何 Run 关联** —— 只有一种可能：
            # 关联行被并发删除或数据异常。此时视图里的 run_id 无从谈起，
            # 用引用行 id 之外的占位会误导调用方 —— 返回 None 更诚实。
            return None
        return _to_info(record, run_id=run_refs[0].run_id)

    async def _register_reference(
        self,
        session: AsyncSession,
        *,
        task: TaskRecord,
        run_uuid: uuid.UUID,
        thread_uuid: uuid.UUID,
        checkpoint_id: str,
        checkpoint_ns: str | None,
        metadata: dict[str, Any] | None,
    ) -> CheckpointRefRecord:
        """**幂等**落库一条引用记录，并**关联**到本次登记的 Run。

        **两级保护**（与 ``RunManager.ensure_run`` 同一手法，规格 §10.2）：

        1. **先查** ``(thread_id, checkpoint_id)`` —— 命中即进入「补关联行」；
        2. **撞约束读回** —— 未命中则插入；撞唯一约束（并发窗口里另一个
           请求刚建过）→ 回滚到 SAVEPOINT → 在同一事务里**再查一次**。

        **跨 Run 复用是允许的**（ADR-0036 D2）—— 引用行**不再持有**
        ``run_id``，因此「同一个 checkpoint 被另一个 Run 登记」不再是冲突，
        而是「**补一条关联行**」。这正是恢复流程要做的动作：
        新 Run 接着旧 Run 的进度继续。

        **仍然是冲突的情形** —— 既有引用行的 ``task_id`` 与本次**不同**：
        同一个 checkpoint 属于**另一个任务**，恢复流程按 Task 找引用时会
        拿到别的任务的进度 —— 那比跨 Run 复用严重得多（ADR-0036 D2）。

        **只翻译「正是那条唯一约束」的冲突** —— 外键违规、NOT NULL 违规等
        别的完整性故障**原样抛出** —— 翻译它们会掩盖真实故障
        （与 RunManager「读不回就重抛原始异常」同一口径，ADR-0033 D3）。

        :param session: 当前会话。
        :param task: 任务记录（租户归属的来源）。
        :param run_uuid: 执行尝试标识。
        :param thread_uuid: 线程标识。
        :param checkpoint_id: Checkpointer 侧的 checkpoint 标识。
        :param checkpoint_ns: Checkpointer 侧的命名空间。
        :param metadata: 执行元数据。
        :return: 落库后的引用记录（新建或既有）。
        :raises CheckpointReferenceError: 同一幂等键已被登记到**另一个任务**；
            或撞了唯一约束却读不回既有行。
        """
        existing = await self._refs.find_by_checkpoint(session, thread_uuid, checkpoint_id)
        if existing is not None:
            return await self._link_run(
                session, existing=existing, task=task, run_uuid=run_uuid
            )

        conflict: IntegrityError | None = None
        try:
            # SAVEPOINT：撞唯一约束后 PostgreSQL 会把整个事务置为 failed，
            # 回滚到 SAVEPOINT 才能在同一事务里继续「再查一次」。
            async with session.begin_nested():
                record = await self._refs.create(
                    session,
                    # 租户由 Task 行反查 —— 调用方无从干预（规格 §11.3.1）。
                    tenant_id=task.tenant_id,
                    task_id=task.id,
                    thread_id=thread_uuid,
                    checkpoint_id=checkpoint_id,
                    checkpoint_ns=checkpoint_ns,
                    checkpoint_metadata=metadata,
                )
                await self._run_refs.create(
                    session, checkpoint_ref_id=record.id, run_id=run_uuid
                )
                return record
        except IntegrityError as exc:
            # **两条唯一约束都要认** —— 引用行的 ``(thread_id, checkpoint_id)``
            # 与关联行的 ``(checkpoint_ref_id, run_id)``。
            #
            # 撞关联行约束的路径：并发窗口里另一个请求**已经**把同一个
            # ``(thread_id, checkpoint_id)`` 关联到了同一个 Run；
            # 本事务先建引用行、再建关联行时撞上。两条约束的处置**相同**
            # （回滚保存点 → 读回 → 走「补关联行」的幂等路径）。
            #
            # **只认其中一条的后果** —— 撞关联行约束时裸 ``IntegrityError``
            # 会穿出 Ports 边界（违 ADR-0033 D3）。
            if not (
                is_unique_violation(exc, _UNIQUE_CONSTRAINT_NAME)
                or is_unique_violation(exc, _RUN_REF_UNIQUE_CONSTRAINT_NAME)
            ):
                # 撞的是**别的**完整性故障（外键违规等）—— 原样抛出。
                raise
            # **原始异常在 except 块结束时被 Python 删除** —— 需要留到块外
            # 抛出，故先存进变量（与 RunManager 同一手法）。
            conflict = exc

        # 撞约束读回：唯一约束保证读到的就是**同一条**引用。
        existing = await self._refs.find_by_checkpoint(session, thread_uuid, checkpoint_id)
        if existing is None:
            # 撞的**正是**那条唯一约束，却读不回既有行（并发方在冲突后
            # 回滚，或本会话的快照看不到那一条）。**仍翻译成领域异常** ——
            # 裸 ``IntegrityError`` 不得穿出 Ports 边界（ADR-0033 D3）；
            # 原始异常以 ``from`` 链保留，日志里仍能看到它。
            assert conflict is not None
            raise CheckpointReferenceError(
                reason="DUPLICATE_REFERENCE",
                message="该 Checkpoint 引用已存在但无法读回",
                details={
                    "thread_id": str(thread_uuid),
                    "checkpoint_id": checkpoint_id,
                },
            ) from conflict
        return await self._link_run(
            session, existing=existing, task=task, run_uuid=run_uuid
        )

    async def _link_run(
        self,
        session: AsyncSession,
        *,
        existing: CheckpointRefRecord,
        task: TaskRecord,
        run_uuid: uuid.UUID,
    ) -> CheckpointRefRecord:
        """把既有引用行**关联**到本次登记的 Run（幂等）。

        **为什么要这一步** —— 解耦之后，「引用 ↔ Run」是**多对多**关系
        （ADR-0036 D1）。同一个 checkpoint 被新 Run 登记时，引用行**不新增**
        （它由 ``(thread_id, checkpoint_id)`` 唯一约束守着），只**多一条
        关联行**。

        **幂等** —— 同一 ``(checkpoint_ref_id, run_id)`` 重复关联**不重复插入**
        （唯一约束保证；先查 + 撞约束读回两级保护）。

        :param session: 当前会话。
        :param existing: 读回的既有引用记录。
        :param task: 本次登记的 Task 记录。
        :param run_uuid: 本次登记的 Run 标识。
        :return: 既有引用记录。
        :raises CheckpointReferenceError: 既有引用属于**另一个任务**。
        """
        if existing.task_id != task.id or existing.tenant_id != task.tenant_id:
            # 同一个 checkpoint 被登记到**另一个任务** —— 串了。
            raise CheckpointReferenceError(
                reason="DUPLICATE_REFERENCE",
                message="该 Checkpoint 引用已被登记到其它任务",
                details={
                    "checkpoint_id": existing.checkpoint_id,
                    "existing_task_id": str(existing.task_id),
                    "given_task_id": str(task.id),
                },
            )

        linked = await self._run_refs.find_by_ref_and_run(
            session, existing.id, run_uuid
        )
        if linked is not None:
            return existing

        conflict: IntegrityError | None = None
        try:
            async with session.begin_nested():
                await self._run_refs.create(
                    session, checkpoint_ref_id=existing.id, run_id=run_uuid
                )
                return existing
        except IntegrityError as exc:
            if not is_unique_violation(exc, _RUN_REF_UNIQUE_CONSTRAINT_NAME):
                raise
            conflict = exc

        # 撞约束读回：唯一约束保证读到的就是**同一条**关联行。
        linked = await self._run_refs.find_by_ref_and_run(
            session, existing.id, run_uuid
        )
        if linked is None:
            assert conflict is not None
            raise CheckpointReferenceError(
                reason="DUPLICATE_REFERENCE",
                message="该 Checkpoint 引用的执行尝试关联已存在但无法读回",
                details={
                    "checkpoint_id": existing.checkpoint_id,
                    "run_id": str(run_uuid),
                },
            ) from conflict
        return existing

    async def _assert_run_belongs_to_task(
        self, session: AsyncSession, run_uuid: uuid.UUID, task: TaskRecord
    ) -> None:
        """校验 Run **属于该 Task** 且与其**同租户**。

        **为什么必须校验** —— 外键只保证「这个 run 存在」，**不保证**
        「这个 run 属于这个 task」。不校验的话，调用方可以把 A 租户的 task
        与 B 租户的 run 关联起来：落库行的 ``tenant_id`` 取自 task，
        ``run_id`` 却指向别的租户 —— 「租户归属被钉死在数据本身」
        （规格 §11.3.1）就只钉了一半。

        :param session: 当前会话。
        :param run_uuid: 待登记的 Run 标识。
        :param task: 任务记录。
        :raises ResourceNotFoundError: Run 不存在。
        :raises CheckpointReferenceError: Run 不属于该 Task 或与其不同租户。
        """
        run = await self._runs.find_by_id(session, run_uuid)
        if run is None:
            raise ResourceNotFoundError(
                "执行尝试不存在", details={"run_id": str(run_uuid)}
            )
        if run.task_id != task.id or run.tenant_id != task.tenant_id:
            raise CheckpointReferenceError(
                reason="RUN_TASK_MISMATCH",
                message="Checkpoint 引用的执行尝试不属于该任务",
                details={
                    "task_id": str(task.id),
                    "run_id": str(run_uuid),
                    "run_task_id": str(run.task_id),
                },
            )

    @staticmethod
    def _assert_thread_matches(
        agent_session: SessionRecord, thread_uuid: uuid.UUID, thread_id: str
    ) -> None:
        """校验 ``thread_id`` 与 ``agent_session.thread_id`` 一致（规格 §13.4）。

        **不一致意味着引用指向了另一个会话的 Checkpoint** —— 恢复时会串。

        :param agent_session: 任务所属的会话记录。
        :param thread_uuid: 待登记的线程标识。
        :param thread_id: 待登记的线程标识（原始字符串，用于诊断）。
        :raises CheckpointReferenceError: 两者不一致。
        """
        if agent_session.thread_id == thread_uuid:
            return
        raise CheckpointReferenceError(
            reason="THREAD_MISMATCH",
            message="Checkpoint 引用的线程与会话不一致",
            details={
                "task_session_id": str(agent_session.id),
                "expected_thread_id": str(agent_session.thread_id),
                "given_thread_id": thread_id,
            },
        )
