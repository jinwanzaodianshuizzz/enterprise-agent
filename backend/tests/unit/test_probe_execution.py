"""探测执行辅助的单元测试（超时边界与异常归一化）。

（Phase 0.7-01 · EA-0701-T04 · 验收 A11 / A17 / A18）

**接缝**：:func:`execute_probe` 是**探测实现内部**的公共入口 ——
数据库探测、Redis 探测与未来的 RabbitMQ / Milvus / MinIO 探测都走它，
从而保证「每次探测有独立超时边界」（规格 §6.1 / §6.3）。

:func:`run_bounded` 是「超时 + 归一化」的**单一实现** ——
探测实现与判定内核的兜底层共用它（规格 §6.1 两层超时）。

**替身纪律**：本文件只替身**本系统自己的协程**（一个不完成的函数），
不 mock PostgreSQL / Redis 的行为，也不 ``sleep`` 等待 ——
超时由 ``asyncio.timeout`` 判定（规格 §10.2）。
"""

from __future__ import annotations

import asyncio

import pytest

from enterprise_agent.infrastructure.health.contracts import (
    ProbeReason,
    ProbeResult,
    ProbeStatus,
)
from enterprise_agent.infrastructure.health.execution import execute_probe, run_bounded

pytestmark = [pytest.mark.unit, pytest.mark.contract]


@pytest.mark.asyncio
async def test_探测超时归一化为超时原因() -> None:
    """探测不完成 → 被超时边界截断 → ``failed`` + 原因 ``timeout``（A11）。

    **不 sleep 等待**：协程直接构造「永不完成」，由 ``asyncio.timeout`` 判定。
    """
    原文 = "connection to server at 10.0.0.7 port 5432 failed"

    async def 永不完成() -> None:
        await asyncio.Event().wait()

    结果 = await execute_probe(0.05, 永不完成)

    assert 结果.status is ProbeStatus.FAILED
    assert 结果.reason is ProbeReason.TIMEOUT
    assert 结果.error_type == "TimeoutError"
    assert 原文 not in repr(结果), "异常原文不得出现在结果里"


@pytest.mark.asyncio
async def test_探测异常归一化为原因枚举并保留类型名() -> None:
    """探测抛异常 → 归一化为原因枚举，**异常类型名随结果回传**（A18）。

    类型名只用于**日志**（服务层统一记录），不进响应。
    """

    async def 抛错() -> None:
        raise ConnectionRefusedError("host 10.0.0.7 password secret")

    结果 = await execute_probe(1.0, 抛错)

    assert 结果.status is ProbeStatus.FAILED
    assert 结果.reason is ProbeReason.CONNECTION_REFUSED
    assert 结果.error_type == "ConnectionRefusedError"
    assert "10.0.0.7" not in repr(结果)
    assert "secret" not in repr(结果)


@pytest.mark.asyncio
async def test_探测成功返回就绪结果与耗时() -> None:
    """探测正常完成 → ``ok``，并带探测耗时。"""

    async def 成功() -> None:
        return None

    结果 = await execute_probe(1.0, 成功)

    assert 结果.status is ProbeStatus.OK
    assert 结果.reason is None
    assert 结果.latency_ms >= 0


@pytest.mark.asyncio
async def test_自定义分类器覆盖默认归一化() -> None:
    """探测可传入**自定义分类器** —— 组件特有语义优先于通用签名表。

    Redis 的认证失败与连接超时有自己的异常类型，不靠消息文本识别。
    """

    async def 抛错() -> None:
        raise ValueError("component specific failure")

    def 分类器(error: BaseException) -> ProbeReason:
        if isinstance(error, ValueError):
            return ProbeReason.AUTHENTICATION_FAILED
        return ProbeReason.UNKNOWN

    结果 = await execute_probe(1.0, 抛错, classifier=分类器)

    assert 结果.reason is ProbeReason.AUTHENTICATION_FAILED
    assert 结果.error_type == "ValueError"


@pytest.mark.asyncio
async def test_有界执行原样透传探测结果() -> None:
    """动作**返回结果**时 → 原样透传（含它自测的耗时）。

    判定内核的兜底层走的就是这条路径 —— 探测实现自己测的耗时
    比外层测的准（它才知道超时边界在哪、超时发生在哪一步）。
    """
    原始 = ProbeResult(status=ProbeStatus.OK, latency_ms=42)

    async def 返回结果() -> ProbeResult:
        return 原始

    结果 = await run_bounded(1.0, 返回结果)

    assert 结果 is 原始, "探测实现的结果必须原样透传"


@pytest.mark.asyncio
async def test_有界执行超时归一化为超时原因() -> None:
    """有界执行的动作不完成 → 截断为 ``failed`` + 原因 ``timeout``。"""

    async def 永不完成() -> ProbeResult:
        await asyncio.Event().wait()
        raise AssertionError("不可达")

    结果 = await run_bounded(0.05, 永不完成)

    assert 结果.status is ProbeStatus.FAILED
    assert 结果.reason is ProbeReason.TIMEOUT
    assert 结果.error_type == "TimeoutError"
