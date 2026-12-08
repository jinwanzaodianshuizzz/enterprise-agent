"""LangGraph Checkpointer 的**装配**（Infrastructure Layer）。

（Phase 2.0c · 切片 C · EA-2C0-T01 / T04 · 规格 §10.2 · ADR-0042 D11）

**这个模块解决什么** —— 把「把 Graph State 落进 PostgreSQL」这件事的
**全部上游约束**收在一处：

* **上游包名与 import 名不同** —— 发行名是
  ``langgraph-checkpoint-postgres``（3.2.1），实现却被上游包装在
  ``langgraph.checkpoint.postgres`` 下。归属表登记的是 **import 名**。
* **上游的建表语句不带 Schema 前缀** —— ``CREATE TABLE IF NOT EXISTS
  checkpoints`` 会建在连接的 ``search_path`` 指向的 Schema 里。
  本模块因此把连接的 ``search_path`` 固定为 ``checkpointer,public``
  （独立 Schema，ADR-0015 默认采用项 9）。
* **上游的建表与行访问有硬约束** —— ``autocommit=True``（否则建表不落库）
  与 ``row_factory=dict_row``（否则行访问抛 ``TypeError``）。

**为什么不直接用上游的 ``from_conn_string``** —— 它只给**一条连接**，
且连接的生命周期绑在那个 async context manager 上：

* 单连接 + Checkpointer 内部那把锁 ⇒ **所有执行串行化**（Worker 的并发
  上限形同虚设）；
* 连接随 async with 退出即关闭 ⇒ 无法作为「进程级长生命周期资源」持有。

因此本模块按上游**支持的池形态**（``AsyncPostgresSaver(conn=pool)``）
自建 ``psycopg_pool`` —— 这正是 ADR-0029 D3「接受上游自带池」的落地形态
（用的就是上游依赖的同一个池库），而不是另写一套池实现。

**本仓库的 DDL 只建空 Schema** —— ``checkpoints`` / ``checkpoint_blobs`` /
``checkpoint_writes`` 三张表**由上游 ``.setup()`` 创建**，
本仓库的版本化 SQL 脚本一个字都不碰（``scripts/sql/V0004__*.sql``）。

**只在 Worker 进程装配** —— API 进程不跑图，装 Checkpointer 只是白占连接
（ADR-0042 D11）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)

#: Checkpointer 的**独立 Schema 名**。
#:
#: **与业务 Schema 分开** —— Checkpointer 的表由上游代码创建、随上游版本
#: 演进；混进 ``runtime`` Schema 会让「本仓库管的表」与「上游管的表」
#: 边界消失（ADR-0015 默认采用项 9）。
CHECKPOINTER_SCHEMA = "checkpointer"

__all__ = [
    "CHECKPOINTER_SCHEMA",
    "CheckpointPointer",
    "CheckpointerHandle",
    "create_checkpointer",
    "read_latest_checkpoint",
]


@dataclass(frozen=True)
class CheckpointPointer:
    """Checkpointer 上一个 checkpoint 的**指针**（标识，不含状态）。

    **只承载标识** —— ``checkpoint_id`` 与 ``checkpoint_ns``；
    **不承载 Graph State** —— 状态快照只在 Checkpointer 侧，
    本仓库的引用表也只存引用与执行元数据（CLAUDE.md §5.3）。

    :param checkpoint_id: checkpoint 标识。
    :param checkpoint_ns: checkpoint 命名空间；可为空。
    """

    checkpoint_id: str
    checkpoint_ns: str | None


@dataclass(frozen=True)
class CheckpointerHandle:
    """Checkpointer 句柄 —— 持有 saver 与**它独占**的连接池。

    **为什么单独一层句柄** —— saver 本身不提供「关闭连接池」的能力
    （池是外部注入的）。把两者绑在一起，释放路径就只有一个入口，
    不会出现「saver 还在用、池已被关掉」的错配。

    :param saver: 上游的 Checkpointer 实现 —— 供编译图时传入。
    :param pool: 本模块建的连接池 —— **由本句柄独占并负责释放**。
    """

    saver: AsyncPostgresSaver
    pool: AsyncConnectionPool[AsyncConnection[dict[str, Any]]]

    async def close(self) -> None:
        """关闭连接池。**幂等** —— 重复调用不抛异常。"""
        try:
            await self.pool.close()
        except Exception:
            logger.exception("Checkpointer 连接池关闭失败（已忽略）")


async def create_checkpointer(
    dsn: str,
    *,
    min_size: int,
    max_size: int,
) -> CheckpointerHandle:
    """创建 Checkpointer（**建表 + 返回句柄**）。

    **启动期一次性调用** —— 上游要求「首次使用必须调 ``.setup()``」，
    而建表是 DDL，**不该**在第一次执行任务时才发生（那会让第一个用户
    请求等一次建表）。

    :param dsn: PostgreSQL 连接串。
    :param min_size: 连接池最小连接数 —— **来自进程配置**
        （``EA_CHECKPOINTER_POOL_MIN_SIZE``；``CLAUDE.md`` §6.1 守卫规则八：
        连接池参数不得硬编码）。
    :param max_size: 连接池最大连接数 —— **来自进程配置**
        （``EA_CHECKPOINTER_POOL_MAX_SIZE``）。
    :return: Checkpointer 句柄。
    :raises RuntimeError: 建表失败 —— 最常见的原因是
        ``checkpointer`` Schema 不存在（版本化 SQL 脚本未执行）。
    """
    pool: AsyncConnectionPool[AsyncConnection[dict[str, Any]]] = AsyncConnectionPool(
        dsn,
        open=False,
        min_size=min_size,
        max_size=max_size,
        kwargs={
            # —— 上游的三条硬约束 ——
            # ``autocommit=True``：``.setup()`` 的建表语句要能落库；
            # ``prepare_threshold=0``：**与上游同款**（上游的
            # ``from_conn_string`` 自己也写死 0）—— 不是可调参数；
            # ``row_factory=dict_row``：上游按列名取行，否则抛 ``TypeError``。
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            # **Schema 定位** —— 上游的建表与查询语句**不带 Schema 前缀**，
            # 靠连接的 ``search_path`` 定位。固定为独立 Schema。
            "options": f"-c search_path={CHECKPOINTER_SCHEMA},public",
        },
    )
    await pool.open()

    try:
        saver = AsyncPostgresSaver(conn=pool)
        # **``.setup()`` 幂等** —— 上游自带版本表，已建过就直接跳过。
        await saver.setup()
    except Exception as exc:
        await pool.close()
        raise RuntimeError(
            "Checkpointer 初始化失败 —— 请确认版本化 SQL 脚本已执行"
            f"（{CHECKPOINTER_SCHEMA} Schema 是否存在）"
        ) from exc

    logger.info("Checkpointer 已就绪：schema=%s", CHECKPOINTER_SCHEMA)
    return CheckpointerHandle(saver=saver, pool=pool)


async def read_latest_checkpoint(
    handle: CheckpointerHandle, *, thread_id: str
) -> CheckpointPointer | None:
    """按 ``thread_id`` 读回该线程**最新**的 checkpoint 标识。

    **为什么在基础设施层** —— 读 Checkpointer 实际状态必须 import
    ``langgraph``，而守卫规则十二规定 ``runtime/`` **不得** import
    ``langgraph`` ⇒ 这个能力只能落在**基础设施层**，
    由**组合层**（``apps/maintenance_worker/``）调用。

    **「最新」的含义** —— 上游的 ``aget_tuple`` 对一个 ``thread_id``
    返回该线程**最近一次**写入的 checkpoint（它内部按 checkpoint 序
    取最新）。恢复路径用它判断「这个 Task 的 thread 上到底有没有状态」。

    **返回 ``None`` 而不抛** —— thread 上**没有** checkpoint 是**正常**
    情形（这个 Task 还没跑到写过状态那一步），不是故障。

    :param handle: Checkpointer 句柄。
    :param thread_id: 线程标识。
    :return: 最新 checkpoint 的指针；该线程**没有** checkpoint 时返回 ``None``。
    """
    checkpoint = await handle.saver.aget_tuple(
        {"configurable": {"thread_id": thread_id}}
    )
    if checkpoint is None:
        return None

    configurable = _configurable_of(checkpoint)
    checkpoint_id = configurable.get("checkpoint_id")
    if not isinstance(checkpoint_id, str) or not checkpoint_id:
        return None
    checkpoint_ns = configurable.get("checkpoint_ns")
    return CheckpointPointer(
        checkpoint_id=checkpoint_id,
        checkpoint_ns=checkpoint_ns if isinstance(checkpoint_ns, str) else None,
    )


def _configurable_of(checkpoint: Any) -> dict[str, Any]:
    """从 checkpoint 元组里取出 ``configurable`` 段。

    **容错** —— 上游的返回形状是 ``CheckpointTuple``，其 ``config`` 是
    ``RunnableConfig``；本模块**不 import 上游的类型**
    （Checkpointer 的实现包有唯一归属），因此按「有就用、没有就空」处理。
    """
    config = getattr(checkpoint, "config", None)
    if not isinstance(config, dict):
        return {}
    configurable = config.get("configurable")
    if not isinstance(configurable, dict):
        return {}
    return configurable
