"""依赖探测契约（Infrastructure Layer · 规格 §6.2）。

**归属层**：契约住在基础设施层，理由与 Phase 0.6-01 §3.1 同源 ——
**定义方与实现方同层**，实现方显式实现协议，契约变更由 mypy 与
运行期检查共同守护。Application 层向下依赖 Infrastructure 层
不违反依赖方向（``CLAUDE.md`` §3 依赖自上而下）。

**这个包不得 import 受限 SDK**（``redis`` / ``sqlalchemy`` 等）——
架构守卫规则五按**顶层包名**匹配，Redis SDK 只能在
``infrastructure/redis/``（ADR-0024 D5-5）。因此：

* 契约与判定逻辑（**本模块**、:mod:`enterprise_agent.infrastructure.health.service`）
  **与 SDK 无关**；
* 探测实现分散在各自的基础设施子包里
  （``infrastructure/database/health.py`` / ``infrastructure/redis/health.py``），
  由 Application 层在装配时注入 —— **判定内核不知道具体依赖是谁**。

**为什么原因必须归一化成枚举**：SQLAlchemy / psycopg / redis-py 的
异常消息普遍带 host、user、库名，甚至连接串片段。健康检查是**高频**
且**响应体常被日志与前端消费**的路径 —— 在这里保留异常原文，
等于开了一条稳定的凭据泄露通道。归一化原因已经足够定位问题类型。
"""

from __future__ import annotations

import asyncio
import errno
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Protocol, runtime_checkable


class ProbeStatus(StrEnum):
    """探测状态（规格 §7.2）。

    * ``OK`` —— 探测成功，组件正常响应。
    * ``FAILED`` —— 探测失败（超时 / 连接被拒 / 认证失败 / DNS 失败 / 其他）。
    * ``SKIPPED`` —— **未探测**：该依赖未启用（未配置连接串），
      或进程不在 ``SERVING`` 阶段。

    **``SKIPPED`` 与 ``FAILED`` 必须区分**：前者是「部署形态」，
    后者是「故障」。把未配置误报成失败，会让开发 / 测试环境整天显示红色。
    """

    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"


class ProbeReason(StrEnum):
    """归一化的失败原因（规格 §6.2）。

    **有限集合，不含任何自由文本** —— 原因名本身不得携带主机地址、
    端口、库名、口令。异常原文既不进响应，也不进日志。
    """

    #: 探测超出超时边界。
    TIMEOUT = "timeout"
    #: 连接被拒绝（对端端口未监听）。
    CONNECTION_REFUSED = "connection_refused"
    #: 连接被重置。
    CONNECTION_RESET = "connection_reset"
    #: 认证失败（口令错误 / 权限不足）。
    AUTHENTICATION_FAILED = "authentication_failed"
    #: DNS 解析失败。
    DNS_FAILURE = "dns_failure"
    #: 依赖存在但尚未就绪（如资源已释放）。
    NOT_READY = "not_ready"
    #: 无法归类。
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """单次探测的结果（规格 §6.2）。

    :param status: 探测状态。
    :param reason: 归一化原因 —— **仅在 ``status == FAILED`` 时有值**。
    :param latency_ms: 探测耗时（毫秒）；``skipped`` 时为 ``0``。
    :param error_type: 失败时的**异常类型名** —— **只用于日志**，
        绝不进响应（规格 §8.4）。异常原文一律不携带。
    """

    status: ProbeStatus
    reason: ProbeReason | None = None
    latency_ms: int = 0
    error_type: str | None = None


@runtime_checkable
class DependencyProbe(Protocol):
    """依赖探测的**统一契约**（规格 §6.1 / §6.2）。

    **是协议而不是鸭子类型** —— 新增依赖时由编译器与运行期共同守护，
    不靠「方法签名碰巧一致」。

    **实现约定**：

    * ``name`` 与资源的 ``name`` **对齐**（如 ``database`` / ``redis``）——
      就绪报告里的依赖标识与资源标识必须是同一个词；
    * ``critical`` 是**显式声明**，不是隐式推断（规格 §5.3）——
      「这个依赖是不是必需的」是领域决策，不由实现细节反推；
    * ``check()`` **不得抛出原始异常** —— 内部异常一律归一化为
      :class:`ProbeResult`（规格 §6.1「异常归一化」）。
      判定内核另有兜底，但实现方自己归一化才是本分；
    * ``check()`` **必须自带超时边界**（规格 §6.1 / §6.3，票面 T05 / T06 §5）
      —— 用 :func:`execute_probe` 包裹**整次探测**即可。
      **判定内核不再套第二层超时** —— 两层超时会互相掩盖，
      且只有探测实现自己知道超时后该如何释放资源
      （如 SQLAlchemy 的 ``async with engine.connect()`` 退出路径）；
    * ``check()`` 必须**只读**、**轻量**、**不新建客户端**。
    """

    @property
    def name(self) -> str:
        """依赖的稳定标识（与资源 ``name`` 对齐）。"""
        ...

    @property
    def critical(self) -> bool:
        """是否为**关键依赖** —— 探测失败是否阻断就绪。"""
        ...

    async def check(self) -> ProbeResult:
        """执行一次探测。"""
        ...


def _exception_chain(error: BaseException) -> tuple[BaseException, ...]:
    """展开异常链 —— 依次产出异常本身及其 ``__cause__`` / ``__context__`` /
    驱动包装的原始异常（SQLAlchemy 的 ``orig``）。

    **为什么要展开**：SQLAlchemy 的 ``OperationalError`` 只是包装层，
    真正说明问题的是 ``orig`` 里的 ``ConnectionRefusedError``；
    不展开就会把所有连接问题都归成 ``unknown``。
    """
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        following: BaseException | None = current.__cause__ or current.__context__
        if following is None:
            original = getattr(current, "orig", None)
            following = original if isinstance(original, BaseException) else None
        current = following
    return tuple(chain)


#: **已知错误签名表** —— 归一化的**兜底层**。
#:
#: **为什么需要它**：psycopg 的 C 实现在建连失败时把底层 ``OSError``
#: **转成了字符串**（``OperationalError("connection failed: ... Connection refused")``），
#: 原始异常对象**不复存在** —— 异常链与错误码都查不到「被拒绝」这个事实。
#: 驱动不给出结构化信息时，只剩签名可认。
#:
#: **为什么这不违反「异常原文不进响应」**：签名表只产出**枚举值**，
#: 命中的原文既不进响应也不进日志 —— 响应里只会看到
#: ``connection_refused`` 这样的固定词。
#:
#: **封闭集合**：只登记**确定无歧义**的套接字 / 驱动签名；
#: 任何不在表内的情形一律落 :attr:`ProbeReason.UNKNOWN`（安全默认）。
_KNOWN_ERROR_SIGNATURES: tuple[tuple[str, ProbeReason], ...] = (
    ("password authentication failed", ProbeReason.AUTHENTICATION_FAILED),
    ("authentication failed", ProbeReason.AUTHENTICATION_FAILED),
    ("connection refused", ProbeReason.CONNECTION_REFUSED),
    ("connection reset", ProbeReason.CONNECTION_RESET),
    ("name or service not known", ProbeReason.DNS_FAILURE),
    ("nodename nor servname provided", ProbeReason.DNS_FAILURE),
    ("temporary failure in name resolution", ProbeReason.DNS_FAILURE),
    ("connection timed out", ProbeReason.TIMEOUT),
    ("timed out", ProbeReason.TIMEOUT),
)


def classify_reason(error: BaseException) -> ProbeReason:
    """把异常归一化为 :class:`ProbeReason`。

    **判定分两层**：

    1. **异常链与错误码**（主路径）—— 按异常**类型**判定，
       不看消息文本。连接被拒 / 被重置 / 超时 / DNS 失败都能在这里命中。
    2. **已知签名表**（兜底）—— 驱动把底层 ``OSError`` 转成字符串、
       结构化信息已丢失时，按封闭签名表判定；命中不了就是
       :attr:`ProbeReason.UNKNOWN`。

    :param error: 待归一化的异常。
    :return: 归一化原因；无法归类时为 :attr:`ProbeReason.UNKNOWN`。
    """
    chain = _exception_chain(error)
    for item in chain:
        if isinstance(item, TimeoutError):
            return ProbeReason.TIMEOUT
        if isinstance(item, ConnectionRefusedError):
            return ProbeReason.CONNECTION_REFUSED
        if isinstance(item, ConnectionResetError):
            return ProbeReason.CONNECTION_RESET
        if isinstance(item, socket.gaierror):
            return ProbeReason.DNS_FAILURE
    for item in chain:
        errno_value = getattr(item, "errno", None)
        if errno_value == errno.ECONNREFUSED:
            return ProbeReason.CONNECTION_REFUSED
        if errno_value == errno.ECONNRESET:
            return ProbeReason.CONNECTION_RESET
        if errno_value == errno.ETIMEDOUT:
            return ProbeReason.TIMEOUT
    return _normalize_by_signature(error)


def _normalize_by_signature(error: BaseException) -> ProbeReason:
    """按**封闭签名表**归一化（兜底层）。

    只读取消息文本做**匹配**，绝不把文本带出本函数 ——
    返回值永远是枚举。
    """
    text = str(error).lower()
    for signature, reason in _KNOWN_ERROR_SIGNATURES:
        if signature in text:
            return reason
    return ProbeReason.UNKNOWN


async def execute_probe(
    timeout_seconds: float,
    operation: Callable[[], Awaitable[None]],
    *,
    classifier: Callable[[BaseException], ProbeReason] = classify_reason,
) -> ProbeResult:
    """在**超时边界内**执行一次探测动作，并归一化其结果。

    **超时边界在探测实现内部**（规格 §6.1 / §6.3，票面 T05 / T06 §5）：
    ``asyncio.timeout()`` 包裹**整次探测** —— 探测实现因此能保证
    「连接借出 → 超时取消 → 退出路径回滚并归还连接」的语义完整
    （规格 §6.3 的 PostgreSQL 连接语义）。

    :param timeout_seconds: 超时边界（秒）。
    :param operation: 被执行的探测动作（无返回值 —— 失败以异常表达）。
    :param classifier: 异常 → 原因的分类器；默认按通用规则归一化，
        组件特有语义（Redis 认证失败等）由实现方传入自己的分类器。
    :return: 归一化结果 —— 异常与超时都**不外抛**。
    """
    started_at = time.monotonic()
    try:
        async with asyncio.timeout(timeout_seconds):
            await operation()
    except TimeoutError:
        result = ProbeResult(
            status=ProbeStatus.FAILED,
            reason=ProbeReason.TIMEOUT,
            error_type=TimeoutError.__name__,
        )
    except Exception as error:  # 异常归一化，不外抛
        result = ProbeResult(
            status=ProbeStatus.FAILED,
            reason=classifier(error),
            error_type=type(error).__name__,
        )
    else:
        result = ProbeResult(status=ProbeStatus.OK)
    elapsed_ms = int((time.monotonic() - started_at) * 1000)
    return replace(result, latency_ms=elapsed_ms)


__all__ = [
    "DependencyProbe",
    "ProbeReason",
    "ProbeResult",
    "ProbeStatus",
    "classify_reason",
    "execute_probe",
]
