"""PostgreSQL 依赖探测实现（Infrastructure Layer · 规格 §6.3）。

**为什么探测实现在数据库子包里**：架构守卫规则五按**顶层包名**匹配，
Redis SDK 只能在 ``infrastructure/redis/``；同理，``infrastructure/health/``
只放**与 SDK 无关**的契约与编排，具体探测实现必须回到各自的子包
（规格 §13.1「关键分层纪律」）。

**复用同一连接池**（规格 §6.3 / 验收 A14）：使用
:class:`~enterprise_agent.infrastructure.database.resource.DatabaseResource`
已持有的 ``AsyncEngine`` —— **不新建池、不新建引擎**。
借连接时 ``pool_pre_ping=True`` 会先探活，数据库真死时借连接即失败，
判定天然正确。

**只读**（验收 A15）：只执行一条 ``SELECT 1``，不触碰任何业务表、
不产生任何写入。

**不单独配置连接池参数**（规则八）：探测没有任何自己的连接参数 ——
它用的是资源已有的引擎。

**超时边界在探测实现内部**（规格 §6.1 / §6.3，票面 T05 §5）：
由 :func:`~enterprise_agent.infrastructure.health.contracts.execute_probe`
用 ``asyncio.timeout()`` 包裹**整次探测**。取消后
``async with engine.connect()`` 的退出路径会回滚并归还连接
（规格 §6.3 的连接语义）—— 只有探测实现自己知道该怎么收尾。
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.infrastructure.health.contracts import (
    ProbeReason,
    ProbeResult,
    ProbeStatus,
    classify_reason,
    execute_probe,
)
from enterprise_agent.infrastructure.lifecycle import ResourceState


def _classify_database_error(error: BaseException) -> ProbeReason:
    """把 SQLAlchemy / psycopg 的异常归一化为共享原因枚举。

    **按异常类型判定，不靠消息文本**（票面 T05 §5）——
    通用规则（异常链 + 错误码 + 封闭签名表）由
    :func:`~enterprise_agent.infrastructure.health.contracts.classify_reason` 提供，
    这里只补 **SQLAlchemy 特有**的类型：

    * ``sqlalchemy.exc.TimeoutError`` —— 连接池取连接超时
      （它**不是**内置 ``TimeoutError``，通用规则按类型判不出来）。
    """
    if isinstance(error, SQLAlchemyTimeoutError):
        return ProbeReason.TIMEOUT
    return classify_reason(error)


class DatabaseProbe:
    """PostgreSQL 探测 —— ``SELECT 1``。

    **关键依赖**（critical）：PostgreSQL 是 Runtime 状态的事实来源
    （基线 §13），不可用时提供核心服务的链路是断的 → 就绪必须不就绪。
    """

    def __init__(self, resource: DatabaseResource, *, timeout_seconds: float) -> None:
        """构造探测。

        :param resource: 已建立的数据库资源（提供连接池）。
        :param timeout_seconds: 单次探测的超时边界（秒）——
            来自 ``EA_HEALTH_PROBE_TIMEOUT_SECONDS``（规格 §6.1）。
        """
        self._resource = resource
        self._timeout_seconds = timeout_seconds

    @property
    def name(self) -> str:
        """依赖标识 —— 与资源 ``name`` 对齐。"""
        return "database"

    @property
    def critical(self) -> bool:
        """PostgreSQL 是**关键依赖**。"""
        return True

    async def check(self) -> ProbeResult:
        """执行一次 ``SELECT 1``。

        **未启用返回 ``skipped``**（不是 ``failed``）—— 未配置连接串是
        **部署形态**，不是故障；「是否必需」由启动期配置校验兑现
        （规格 §5.1）。

        **异常与超时一律归一化**，不向调用方抛原始异常（规格 §6.1）。
        失败日志由**判定内核统一记录**（规格 §8.4）—— 本模块不重复记日志。
        """
        if not self._resource.configured:
            return ProbeResult(status=ProbeStatus.SKIPPED)
        if self._resource.state is ResourceState.RELEASED:
            # 资源已释放 —— 探测它没有意义（连接池已经没了）。
            return ProbeResult(status=ProbeStatus.SKIPPED)

        async def _run_readonly_probe() -> None:
            async with self._resource.engine.connect() as connection:
                await connection.scalar(text("SELECT 1"))

        return await execute_probe(
            self._timeout_seconds,
            _run_readonly_probe,
            classifier=_classify_database_error,
        )


__all__ = ["DatabaseProbe"]
