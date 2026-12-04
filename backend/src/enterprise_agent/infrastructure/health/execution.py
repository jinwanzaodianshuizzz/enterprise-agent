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
    "skipped_result_if_unavailable",
]


def skipped_result_if_unavailable(
    *,
    configured: bool,
    state: ResourceState,
) -> ProbeResult | None:
    """资源不可用时给出 ``skipped`` 结果 —— 可用时返回 ``None``。

    **「未启用」不等于「失败」**（规格 §5.1）：未配置连接串是**部署形态**，
    资源已释放是**生命周期结束** —— 两者都不是故障。把它们误报成 ``failed``，
    会让开发 / 测试环境整天显示红色。

    **两个探测实现共用这一处前置判定** —— 判定口径必须一致，
    不能各写各的（否则同一个语义在两个依赖上表现不同）。

    :param configured: 资源是否已配置（未配置 = 未启用）。
    :param state: 资源当前状态（内存态查询，不触发远端 IO）。
    :return: ``skipped`` 结果；资源可用时为 ``None``（调用方继续探测）。
    """
    if not configured or state is ResourceState.RELEASED:
        return ProbeResult(status=ProbeStatus.SKIPPED)
    return None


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
