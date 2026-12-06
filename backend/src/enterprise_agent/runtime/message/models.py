"""``runtime.agent_message`` 表的 ORM 映射。

消息历史 —— PostgreSQL 是消息历史的**事实来源**（``CLAUDE.md`` §4 红线 5）。
消息**只追加**，因此该表没有 ``updated_at``（DDL 事实）。

``(session_id, seq)`` 唯一 —— 同一会话内的消息序号不重复，
消费端据此保证顺序与幂等（ADR-0019 R2：``seq`` 作用域是 **Session 内**）。

**两个属性名与列名不同**（declarative 保留名 / 关键字）：

* ``metadata`` 是 declarative 的保留属性名 → 属性名取 ``message_metadata``，
  **列名保持** ``metadata``（与 ``execution_checkpoint_ref.checkpoint_metadata``
  同一手法）；
* ``role`` 取值域由 DDL 的 CHECK 约束表达（``agent_message_role_check``），
  ORM 侧用 ``StrEnum`` 生成**同一份**约束文本 —— 枚举成员顺序**必须**与
  DDL 书写顺序一致，否则一致性守卫的取值域比对会失败。

约束与 DDL（``scripts/sql/V0001__initial_schema.sql``）**逐字一致**。
"""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Integer,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from enterprise_agent.infrastructure.database.orm import (
    JSONB,
    Base,
    CommonColumnsMixin,
    CreatedAtMixin,
    check_constraint_name,
    enum_check_sqltext,
    foreign_key_name,
    primary_key_name,
    unique_constraint_name,
)

__all__ = ["AgentMessage", "MessageRole"]


class MessageRole(StrEnum):
    """消息角色（DDL：``agent_message_role_check``）。

    取值面向**业务语义**；应用层负责与 LangGraph 的
    ``human`` / ``ai`` / ``tool`` / ``system`` 映射（ADR-0019 R1）。

    **成员顺序即 DDL 书写顺序** —— 一致性守卫逐项比对取值域。
    """

    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


class AgentMessage(Base, CommonColumnsMixin, CreatedAtMixin):
    """消息 —— 会话内的一条历史记录。"""

    __tablename__ = "agent_message"
    __table_args__: Any = (
        PrimaryKeyConstraint("id", name=primary_key_name("agent_message")),
        UniqueConstraint(
            "session_id",
            "seq",
            name=unique_constraint_name("agent_message", "session_id", "seq"),
        ),
        CheckConstraint(
            enum_check_sqltext("role", MessageRole),
            name=check_constraint_name("agent_message", "role"),
        ),
        {"schema": "runtime"},
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "iam.tenant.id",
            name=foreign_key_name("agent_message", "tenant_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_session.id",
            name=foreign_key_name("agent_message", "session_id"),
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    #: 归属的 Task —— **Phase 1.2 恒为 NULL**（ADR-0039 D3）：
    #: Task 行建不出来（``config_snapshot_id`` 是 ``NOT NULL`` 外键，
    #: 而 PG 里没有配置数据），R3 的义务推迟到 Phase 2 切片 B。
    task_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_task.id",
            name=foreign_key_name("agent_message", "task_id"),
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    #: 归属的 Run —— 同 :attr:`task_id`，本阶段恒为 NULL。
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "runtime.agent_run.id",
            name=foreign_key_name("agent_message", "run_id"),
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    #: 会话内消息序号 —— 单调递增，唯一约束 ``(session_id, seq)``。
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    #: DDL 列名是 ``metadata`` —— 与 declarative 的保留属性名冲突，
    #: 属性另取 ``message_metadata``，**列名保持不变**。
    message_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        "metadata", JSONB, nullable=True
    )
