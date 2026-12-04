"""依赖探测的执行入口（Infrastructure Layer · 规格 §6.1 / §6.3）。

**为什么单独成模块**：:mod:`enterprise_agent.infrastructure.health.contracts`
只放**契约**（协议、枚举、结果数据类、归一化规则）；**执行一次探测**
（超时包裹、前置判定、结果归一化）是另一种变化原因 —— 两者住同一个文件时，
改契约会顺手改执行逻辑，改执行逻辑又会碰契约。分开住，每个文件只有一个
改动理由。

**本模块不得 import 受限 SDK**（架构守卫规则五按**顶层包名**匹配）：
探测实现分散在各自的基础设施子包（``infrastructure/database/health.py`` /
``infrastructure/redis/health.py``），由 Application 层在装配时注入。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace

from enterprise_agent.infrastructure.health.contracts import (
    ProbeReason,
    ProbeResult,
    ProbeStatus,
    classify_reason,
)
from enterprise_agent.infrastructure.lifecycle import ResourceState

__all__ = [
    "execute_probe",
    "is_probe_skipped",
    "run_bounded",
]


def is_probe_skipped(
    *,
    configured: bool,
    state: ResourceState,
) -> bool:
    """资源不可用时，本次探测应当**跳过**（结果记 ``skipped``）。

    **「未启用」不等于「失败」**（规格 §5.1）：未配置连接串是**部署形态**，
    资源已释放是**生命周期结束** —— 两者都不是故障。把它们误报成 ``failed``，
    会让开发 / 测试环境整天显示红色。

    **两个探测实现共用这一处前置判定** —— 判定口径必须一致，
    不能各写各的（否则同一个语义在两个依赖上表现不同）。

    :param configured: 资源是否已配置（未配置 = 未启用）。
    :param state: 资源当前状态（内存态查询，不触发远端 IO）。
    :return: ``True`` 表示资源不可用、探测应跳过。
    """
    return not configured or state is ResourceState.RELEASED


async def run_bounded(
    timeout_seconds: float,
    operation: Callable[[], Awaitable[ProbeResult | None]],
    *,
    classifier: Callable[[BaseException], ProbeReason] = classify_reason,
) -> ProbeResult:
    """在**超时边界内**执行一次动作，并把结果**归一化**。

    **这是「超时 + 归一化」的单一实现** —— 探测实现自己的超时边界
    （规格 §6.1 / §6.3）与判定内核的兜底超时**走同一段代码**，
    两条路径的行为不会漂移。

    :param timeout_seconds: 超时边界（秒）。
    :param operation: 被执行的动作。返回 ``ProbeResult`` → **原样透传**
        （含它自己测的耗时 —— 调用方最清楚耗时该怎么算）；
        返回 ``None`` → 视为**成功**（``ok``），耗时由本函数测量。
    :param classifier: 异常 → 原因的分类器；默认按通用规则归一化，
        组件特有语义（Redis 认证失败等）由实现方传入自己的分类器。
    :return: 归一化结果 —— 超时与异常都**不外抛**。
    """
    started_at = time.monotonic()
    try:
        async with asyncio.timeout(timeout_seconds):
            outcome = await operation()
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
        if outcome is None:
            result = ProbeResult(status=ProbeStatus.OK)
        else:
            # **原样透传** —— 探测实现自己测的耗时比外层测的准
            # （它才知道超时边界在哪、超时发生在哪一步）。
            return outcome
    elapsed_ms = int((time.monotonic() - started_at) * 1000)
    return replace(result, latency_ms=elapsed_ms)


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
    return await run_bounded(timeout_seconds, operation, classifier=classifier)
