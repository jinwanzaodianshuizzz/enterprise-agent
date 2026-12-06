"""Repository 的**技术基座**（Infrastructure Layer）。

**边界**：本模块只提供**不含业务语义**的通用数据访问骨架 ——
「按主键取一条」「不存在时抛业务异常」。**不含任何具体表的逻辑**，
业务 Repository（Runtime 层 / Application 层）继承本基座并自带上层契约。

**为什么不放在 ``shared/``**：本基座依赖 SQLAlchemy 的 ``AsyncSession``，
是**技术能力**而非跨层通用基础类型；放在 Infrastructure 层与
:mod:`enterprise_agent.infrastructure.database.orm`（ORM 基线）同处，
符合 Spec D2「声明式基类与公共 Mixin 属基础设施层」的落位。

**Repository 的四条硬约定**（Spec D6，工单 #21/#22/#23）：

1. **不调用** ``commit()`` / ``rollback()`` —— 事务边界由调用方用
   ``transaction()`` / ``read_session()`` 划定；
2. **不捕获并吞掉异常** —— 异常向上传播，由 ``transaction()`` 触发回滚；
3. **不返回裸 ORM 对象** —— 返回领域值对象 / DTO；
4. **不直接持有连接** —— 只用传入的会话。

**方法签名的两种形态**：

* ``find_by_id(session, entity_id) -> DTO | None`` —— 不存在返回 ``None``；
* ``get_by_id(session, entity_id) -> DTO`` —— 不存在抛
  :class:`~enterprise_agent.shared.exceptions.ResourceNotFoundError`
  （调用方据此区分「找不到」与「数据库故障」）。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any, ClassVar, Generic, TypeVar, cast

from sqlalchemy.engine import CursorResult, Result
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.shared.exceptions import ResourceNotFoundError

#: ORM 模型类型（SQLAlchemy 声明式类）。
M = TypeVar("M", bound=Any)
#: 对外的领域值对象 / DTO 类型。
D = TypeVar("D")

__all__ = ["Repository", "affected_rows", "is_unique_violation"]


def affected_rows(result: Result[Any]) -> int:
    """返回 UPDATE / DELETE 的**受影响行数**。

    **条件更新的成败判定一律走这里**（Spec D6）：行数为 ``0`` 说明
    「WHERE 条件未命中」—— 可能是并发下的状态已被别人改掉，
    也可能是目标不存在。**不要**用「先查后写」判断。

    :param result: ``session.execute(update_stmt)`` 的返回值。
    :return: 受影响行数。
    """
    return cast(CursorResult[Any], result).rowcount


def is_unique_violation(exc: IntegrityError, constraint_name: str) -> bool:
    """判断完整性异常是否**正是**撞上了指定的那条唯一约束。

    **为什么这么挑** —— ``IntegrityError`` 还可能是外键违规、NOT NULL 违规
    等**别的**故障；把它们一律翻译成「重复登记」会**掩盖真实故障**
    （ADR-0033 D3、ADR-0035 D3 同一口径）。

    **这是幂等实现的关键判定** —— 只有「正是那条唯一约束」才允许走
    「SAVEPOINT 回滚 → 读回既有行」那条路。

    :param exc: SQLAlchemy 的完整性异常。
    :param constraint_name: 期望的唯一约束名。
    :return: 撞的正是该约束时返回 ``True``。
    """
    diag = getattr(exc.orig, "diag", None)
    return getattr(diag, "constraint_name", None) == constraint_name


class Repository(Generic[M, D]):
    """通用 Repository 基座。

    子类必须声明：

    * ``model`` —— 对应的 ORM 模型类；
    * ``entity_name`` —— 实体名（用于「找不到」的报错文本）。
    """

    #: 对应的 ORM 模型类。
    model: ClassVar[type[Any]]
    #: 实体名 —— 出现在「找不到」的业务异常消息里。
    entity_name: ClassVar[str] = "实体"

    def __init__(self, to_dto: Callable[[M], D]) -> None:
        """构造仓储。

        :param to_dto: ORM 对象 → 领域值对象的转换函数。
            **由调用方注入** —— 基座不感知任何业务字段。
        """
        self._to_dto = to_dto

    async def find_by_id(self, session: AsyncSession, entity_id: uuid.UUID) -> D | None:
        """按主键查找。

        **为什么用 ``populate_existing=True``** —— ``session.get()`` 默认**返回
        identity map 里已有的实例**，**不刷新**它的属性。而一次 ``UPDATE`` 会让
        该实例的列值**过期**（expired）—— 随后的属性访问会触发**惰性加载**，
        而惰性加载需要 greenlet 上下文，在 DTO 转换这种**同步**调用里会抛
        ``MissingGreenlet``。

        这不是理论问题：**任何「先 UPDATE 再 find_by_id」的调用序列都会撞上**
        （实测：UPDATE 之后 ``find_by_id`` 抛 ``MissingGreenlet``，
        加 ``populate_existing=True`` 即恢复）。``populate_existing=True``
        让本次查询**无条件刷新**实例属性，代价是一次额外的列读取 ——
        换来的是「读到的永远是数据库当前值」这条正确性保证。

        :param session: 外部传入的会话 —— 本方法**不开事务、不提交**。
        :param entity_id: 实体主键。
        :return: 领域值对象；不存在时返回 ``None``。
        """
        obj = await session.get(self.model, entity_id, populate_existing=True)
        if obj is None:
            return None
        return self._to_dto(obj)

    async def get_by_id(self, session: AsyncSession, entity_id: uuid.UUID) -> D:
        """按主键获取 —— **不存在即业务错误**。

        :param session: 外部传入的会话。
        :param entity_id: 实体主键。
        :return: 领域值对象。
        :raises ResourceNotFoundError: 实体不存在。
        """
        result = await self.find_by_id(session, entity_id)
        if result is None:
            raise ResourceNotFoundError(
                f"{self.entity_name}不存在",
                details={"id": str(entity_id)},
            )
        return result
