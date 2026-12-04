"""健康判定内核的单元测试（HealthService）。

（Phase 0.7-01 · EA-0701-T04）

**接缝**：本文件打的是 :class:`HealthService` 这一层 —— 判定逻辑、
缓存与并发合并都在这里，端点测试与本文件**打同一套代码**
（规格 §10.1「一个接缝优先」）。

**替身纪律**（规格 §10.2）：替身只替换**本系统自己的协议实现**
（``DependencyProbe``），用来制造「失败 / 超时 / 慢响应」这些
真实实例难以稳定复现的场景 —— **不 mock PostgreSQL / Redis 的行为**。

覆盖验收标准：A8 / A9 / A10 / A11 / A12 / A18 / A20 / A21 / A22 / A23 / A24。
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from enterprise_agent.infrastructure.health.contracts import (
    ProbeReason,
    ProbeResult,
    ProbeStatus,
    classify_reason,
)
from enterprise_agent.infrastructure.health.execution import execute_probe
from enterprise_agent.infrastructure.health.service import HealthService
from enterprise_agent.infrastructure.lifecycle import ProcessPhase
from enterprise_agent.shared.request_context import (
    RequestContext,
    bind_request_context,
    reset_request_context,
)

from .._support.probes import 计数探测

pytestmark = [pytest.mark.unit, pytest.mark.contract]


class 替身探测(计数探测):
    """``DependencyProbe`` 协议的可控替身（公共替身 + 故障场景）。

    **只实现本系统自己的协议** —— 外部系统的行为不在这里伪造。

    **超时边界由替身自己带**（契约要求：``check()`` 必须自带超时，
    规格 §6.1 / §6.3，票面 T05 / T06 §5）—— 替身用**同一个公共入口**
    :func:`~enterprise_agent.infrastructure.health.execution.execute_probe`
    包裹自己的协程，与真实探测实现的行为一致。

    ``违反超时契约=True`` 时**故意不带**自己的超时边界 ——
    用来验证判定内核的**兜底超时**能兜住这种实现。
    """

    def __init__(
        self,
        名字: str,
        *,
        关键: bool = True,
        结果: ProbeResult | None = None,
        异常: BaseException | None = None,
        永不完成: bool = False,
        违反超时契约: bool = False,
        超时: float = 0.05,
    ) -> None:
        super().__init__(名字, 关键=关键, 结果=结果)
        self._异常 = 异常
        self._永不完成 = 永不完成
        self._违反超时契约 = 违反超时契约
        self._超时 = 超时
        #: 开始执行时置位 —— 并发用例据此确认探测已在执行。
        self.已开始 = asyncio.Event()
        #: 放行执行 —— 并发用例据此精确控制探测的完成时刻。
        #: **默认已放行**（普通用例直接跑完）；并发用例先 ``clear()``。
        self.放行 = asyncio.Event()
        self.放行.set()

    async def check(self) -> ProbeResult:
        self.调用次数 += 1
        self.已开始.set()
        await self.放行.wait()
        if self._异常 is not None:
            # **违反契约的替身**：直接抛原始异常 ——
            # 判定内核必须兜底归一化，绝不外抛（规格 §13.6）。
            raise self._异常
        if self._永不完成:
            if self._违反超时契约:
                # **违反超时契约**：探测实现没有自带超时边界 ——
                # 判定内核的兜底超时必须兜住它。
                await asyncio.Event().wait()

            async def _永不完成() -> None:
                await asyncio.Event().wait()

            return await execute_probe(self._超时, _永不完成)
        return self._结果


def _服务(
    探测列表: list[替身探测],
    *,
    阶段: ProcessPhase = ProcessPhase.SERVING,
    缓存时长: float = 5.0,
    探测超时: float = 2.0,
    时钟=None,
) -> HealthService:
    """构造一个绑定了替身探测的健康服务。"""
    服务 = HealthService(
        phase_provider=lambda: 阶段,
        cache_ttl_seconds=缓存时长,
        probe_timeout_seconds=探测超时,
        **({"clock": 时钟} if 时钟 is not None else {}),
    )
    服务.bind(探测列表, [])
    return 服务


def _查项(报告, 分区: str, 名字: str):
    """从报告的某个分区里取出指定项。"""
    集合 = getattr(报告, 分区)
    for 项 in 集合:
        if 项.name == 名字:
            return 项
    raise AssertionError(f"{分区} 分区里没有 {名字} 项：{[项.name for 项 in 集合]}")


# --------------------------------------------------------------------------------------
# 依赖分级（验收 A8 / A9 / A10 / A12）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_关键依赖失败导致不就绪() -> None:
    """关键依赖探测失败 → 就绪判定为**不就绪**（A8）。"""
    探测 = 替身探测(
        "database",
        结果=ProbeResult(status=ProbeStatus.FAILED, reason=ProbeReason.CONNECTION_REFUSED),
    )
    报告 = await _服务([探测]).evaluate()

    assert 报告.ready is False
    项 = _查项(报告, "checks", "database")
    assert 项.status is ProbeStatus.FAILED
    assert 项.reason is ProbeReason.CONNECTION_REFUSED


@pytest.mark.asyncio
async def test_可选依赖失败仍然就绪() -> None:
    """可选依赖探测失败 → **仍然就绪**，失败项落在 ``optional`` 分区（A9）。"""
    探测 = 替身探测(
        "redis",
        关键=False,
        结果=ProbeResult(status=ProbeStatus.FAILED, reason=ProbeReason.TIMEOUT),
    )
    报告 = await _服务([探测]).evaluate()

    assert 报告.ready is True, "可选依赖失败不得摘流"
    项 = _查项(报告, "optional", "redis")
    assert 项.status is ProbeStatus.FAILED
    assert 项.reason is ProbeReason.TIMEOUT
    assert "redis" not in [项.name for 项 in 报告.checks], "可选依赖不得混进判定项"


@pytest.mark.asyncio
async def test_关键依赖未启用不阻断就绪() -> None:
    """关键依赖 ``skipped``（未启用）→ **不阻断就绪**（A10）。

    「是否必需」由启动期配置校验兑现 —— 探针只回答「此刻是否可用」。
    """
    探测 = 替身探测("database", 结果=ProbeResult(status=ProbeStatus.SKIPPED))
    报告 = await _服务([探测]).evaluate()

    assert 报告.ready is True
    项 = _查项(报告, "checks", "database")
    assert 项.status is ProbeStatus.SKIPPED


@pytest.mark.asyncio
async def test_判定项与非判定项物理隔离() -> None:
    """``checks`` 内每一项都参与判定；``optional`` 内每一项都不参与（A12）。"""
    关键 = 替身探测("database", 关键=True)
    可选 = 替身探测("redis", 关键=False)
    报告 = await _服务([关键, 可选]).evaluate()

    assert [项.name for 项 in 报告.checks] == ["configuration", "database"]
    assert [项.name for 项 in 报告.optional] == ["redis"]
    assert all(项.critical for 项 in 报告.checks if 项.name != "configuration")
    assert not any(项.critical for 项 in 报告.optional)


# --------------------------------------------------------------------------------------
# 异常归一化与超时（验收 A11 / A18）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_探测异常归一化为原因枚举() -> None:
    """探测抛出原始异常 → 归一化为失败 + 原因枚举，**不透出异常原文**（A18）。"""
    原文 = "connection to server at 10.0.0.7 port 5432 failed: password authentication failed"
    探测 = 替身探测(
        "database",
        异常=ConnectionRefusedError(原文),
    )
    报告 = await _服务([探测]).evaluate()

    项 = _查项(报告, "checks", "database")
    assert 项.status is ProbeStatus.FAILED
    assert 项.reason is ProbeReason.CONNECTION_REFUSED
    assert "10.0.0.7" not in repr(报告)
    assert "password" not in repr(报告)


@pytest.mark.asyncio
async def test_探测超时归一化为超时原因() -> None:
    """探测永不完成 → 被超时边界截断 → 原因 ``timeout``（A11）。

    **不 sleep 等待**：替身探测自己构造「永不完成」的协程，
    由 ``execute_probe`` 内的 ``asyncio.timeout`` 判定 ——
    **超时边界在探测实现内部**（规格 §6.3，票面 T05 / T06 §5），
    替身与真实探测实现走**同一个**超时入口。
    """
    探测 = 替身探测("database", 永不完成=True)
    报告 = await _服务([探测]).evaluate()

    项 = _查项(报告, "checks", "database")
    assert 项.status is ProbeStatus.FAILED
    assert 项.reason is ProbeReason.TIMEOUT


@pytest.mark.asyncio
async def test_失败日志只记一处且不含异常原文(caplog: pytest.LogCaptureFixture) -> None:
    """探测失败 → **只记一条**日志，含依赖名 / 原因 / 异常类型名 / 阶段。

    **不含异常原文**（原文带 host / user / 库名 —— 规格 §8.4）。
    """
    原文 = "connection to server at 10.0.0.7 port 5432 failed: password authentication failed"
    探测 = 替身探测("database", 异常=ConnectionRefusedError(原文))

    with caplog.at_level(logging.WARNING):
        await _服务([探测]).evaluate()

    失败日志 = [记录 for 记录 in caplog.records if 记录.levelno >= logging.WARNING]
    assert len(失败日志) == 1, f"失败日志必须只有一条，实际 {len(失败日志)} 条"

    文本 = 失败日志[0].getMessage()
    assert "database" in 文本, "日志必须含依赖名"
    assert ProbeReason.CONNECTION_REFUSED.value in 文本, "日志必须含归一化原因"
    assert "ConnectionRefusedError" in 文本, "日志必须含异常类型名"
    assert ProcessPhase.SERVING.value in 文本, "日志必须含阶段"
    assert "10.0.0.7" not in 文本, "日志不得含异常原文"
    assert "password" not in 文本, "日志不得含异常原文"


@pytest.mark.asyncio
async def test_失败日志含请求标识(caplog: pytest.LogCaptureFixture) -> None:
    """失败日志**含 ``request_id``** —— 排障时要能把这条日志与请求对上。

    ``request_id`` 由**判定内核显式写入**（规格 §8.4）——
    作为 ``extra`` 字段（工程惯例：``JsonFormatter`` 把 ``extra`` 输出为
    **顶层键**），不依赖日志过滤器补写（过滤器只挂在根 Handler 上）。
    """
    探测 = 替身探测(
        "database",
        结果=ProbeResult(status=ProbeStatus.FAILED, reason=ProbeReason.CONNECTION_REFUSED),
    )
    上下文 = RequestContext(
        request_id="req-探针-001",
        method="GET",
        path="/health/ready",
    )
    令牌 = bind_request_context(上下文)
    try:
        with caplog.at_level(logging.WARNING):
            await _服务([探测]).evaluate()
    finally:
        reset_request_context(令牌)

    失败日志 = [记录 for 记录 in caplog.records if 记录.levelno >= logging.WARNING]
    assert len(失败日志) == 1
    assert getattr(失败日志[0], "request_id", None) == "req-探针-001", (
        "失败日志必须带 request_id 字段"
    )


@pytest.mark.asyncio
async def test_无请求上下文时失败日志不写空请求标识(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """**没有请求上下文** → 日志**不写** ``request_id`` 字段。

    与工程既有口径一致（``RequestIdFilter``）：不写空值，
    避免检索结果里出现一片空字段。
    """
    探测 = 替身探测(
        "database",
        结果=ProbeResult(status=ProbeStatus.FAILED, reason=ProbeReason.CONNECTION_REFUSED),
    )

    with caplog.at_level(logging.WARNING):
        await _服务([探测]).evaluate()

    失败日志 = [记录 for 记录 in caplog.records if 记录.levelno >= logging.WARNING]
    assert len(失败日志) == 1
    assert not hasattr(失败日志[0], "request_id"), "无请求上下文时不得写空 request_id"


@pytest.mark.asyncio
async def test_探测违反超时契约时内核兜底超时兜住() -> None:
    """探测实现**违反契约**（没有自带超时）→ 内核兜底超时兜住。

    **为什么必须有兜底**：探测实现不遵守契约时，就绪请求会**无限期挂住** ——
    比返回 503 危险得多。兜底超时保证最坏情况是「超时失败」。
    """
    探测 = 替身探测("database", 永不完成=True, 违反超时契约=True)
    # 探测超时 0.05 秒 → 内核兜底 0.1 秒（严格宽于探测超时）。
    报告 = await _服务([探测], 探测超时=0.05).evaluate()

    项 = _查项(报告, "checks", "database")
    assert 项.status is ProbeStatus.FAILED
    assert 项.reason is ProbeReason.TIMEOUT, "兜底超时必须归一化为 timeout"


@pytest.mark.asyncio
async def test_探测自带超时时由探测实现给出原因() -> None:
    """探测实现**遵守契约**时，失败原因由**它自己**给出。

    内核兜底**严格宽于**探测超时 —— 两层同值会互相掩盖，
    失败原因可能从 ``timeout`` 退化成 ``unknown``。
    """
    探测 = 替身探测("database", 永不完成=True, 超时=0.05)
    报告 = await _服务([探测], 探测超时=0.05).evaluate()

    项 = _查项(报告, "checks", "database")
    assert 项.status is ProbeStatus.FAILED
    assert 项.reason is ProbeReason.TIMEOUT


def test_异常归一化按异常链判定() -> None:
    """归一化的**主路径**是异常链与错误码 —— 按异常**类型**判定。

    消息文本里带主机地址 —— 主路径不看文本。
    """
    assert classify_reason(ConnectionRefusedError("refused")) is ProbeReason.CONNECTION_REFUSED
    assert classify_reason(ConnectionResetError("reset")) is ProbeReason.CONNECTION_RESET
    assert classify_reason(TimeoutError("slow")) is ProbeReason.TIMEOUT
    assert classify_reason(RuntimeError("随便什么")) is ProbeReason.UNKNOWN

    包装 = RuntimeError("wrapper")
    包装.__cause__ = ConnectionRefusedError("inner")
    assert classify_reason(包装) is ProbeReason.CONNECTION_REFUSED


def test_驱动丢失原始异常时按封闭签名表兜底() -> None:
    """驱动把底层 ``OSError`` 转成字符串时（psycopg 的 C 实现即如此），
    按**封闭签名表**兜底归一化；命中不了就是 ``unknown``。

    签名表只产出枚举 —— 原文既不进响应也不进日志。
    """
    assert (
        classify_reason(
            RuntimeError('connection failed: could not receive data: Connection refused')
        )
        is ProbeReason.CONNECTION_REFUSED
    )
    assert (
        classify_reason(RuntimeError("FATAL: password authentication failed for user"))
        is ProbeReason.AUTHENTICATION_FAILED
    )
    assert (
        classify_reason(RuntimeError("Name or service not known"))
        is ProbeReason.DNS_FAILURE
    )
    assert classify_reason(RuntimeError("完全无法归类的故障")) is ProbeReason.UNKNOWN


# --------------------------------------------------------------------------------------
# 缓存与并发合并（验收 A20 / A21 / A22 / A23）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_第二次判定命中缓存不再执行探测() -> None:
    """TTL 内的重复判定**不再**执行探测（A20）。"""
    探测 = 替身探测("database")
    服务 = _服务([探测])

    await 服务.evaluate()
    await 服务.evaluate()

    assert 探测.调用次数 == 1


@pytest.mark.asyncio
async def test_失败结果同样被缓存() -> None:
    """**失败也缓存** —— 故障期不反复打远端（A21）。"""
    探测 = 替身探测(
        "database", 结果=ProbeResult(status=ProbeStatus.FAILED, reason=ProbeReason.TIMEOUT)
    )
    服务 = _服务([探测])

    await 服务.evaluate()
    await 服务.evaluate()

    assert 探测.调用次数 == 1, "失败结果必须被缓存 —— 否则用健康检查给故障依赖做压测"


@pytest.mark.asyncio
async def test_缓存过期后重新执行探测() -> None:
    """缓存过期后**重新执行**探测 —— 拉取式失效，无后台定时任务（A22）。"""
    时刻 = [1000.0]
    探测 = 替身探测("database")
    服务 = _服务([探测], 缓存时长=5.0, 时钟=lambda: 时刻[0])

    await 服务.evaluate()
    时刻[0] += 4.0
    await 服务.evaluate()
    assert 探测.调用次数 == 1, "TTL 未到不得重新探测"

    时刻[0] += 2.0
    await 服务.evaluate()
    assert 探测.调用次数 == 2, "TTL 到期必须重新探测"


@pytest.mark.asyncio
async def test_并发判定合并为一次实际探测() -> None:
    """并发 N 次判定 → 实际探测执行**恰好 1 次**（A23）。"""
    探测 = 替身探测("database")
    服务 = _服务([探测])

    探测.放行.clear()
    任务 = [asyncio.create_task(服务.evaluate()) for _ in range(10)]
    await 探测.已开始.wait()
    探测.放行.set()
    报告们 = await asyncio.gather(*任务)

    assert 探测.调用次数 == 1, "并发探针必须合并为一次实际执行"
    assert all(报告.ready for 报告 in 报告们)


@pytest.mark.asyncio
async def test_禁用缓存时并发判定仍合并为一次() -> None:
    """**TTL = 0（不缓存）时并发合并依然成立**。

    并发合并与结果缓存是**两条并列机制**（规格 §7.3）——
    缓存关闭只应影响「跨请求复用」，不应让「同一批并发」退化成
    N 次实际执行：故障期探针会变成压测源。
    """
    探测 = 替身探测("database")
    服务 = _服务([探测], 缓存时长=0.0)

    探测.放行.clear()
    任务 = [asyncio.create_task(服务.evaluate()) for _ in range(10)]
    await 探测.已开始.wait()
    探测.放行.set()
    报告们 = await asyncio.gather(*任务)

    assert 探测.调用次数 == 1, "并发合并不得依赖结果缓存是否开启"
    assert all(报告.ready for 报告 in 报告们)


@pytest.mark.asyncio
async def test_禁用缓存时顺序判定各自重新探测() -> None:
    """TTL = 0 时**顺序**请求各自重新探测 —— 缓存确实关闭了。"""
    探测 = 替身探测("database")
    服务 = _服务([探测], 缓存时长=0.0)

    await 服务.evaluate()
    await 服务.evaluate()

    assert 探测.调用次数 == 2, "TTL 为 0 时不得复用上一次结果"


# --------------------------------------------------------------------------------------
# 阶段联动（验收 A24）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_非就绪阶段不执行任何探测() -> None:
    """进程不在 ``SERVING`` → **不执行任何探测**，全部 ``skipped``（A24）。"""
    for 阶段 in (
        ProcessPhase.INITIALIZING,
        ProcessPhase.DRAINING,
        ProcessPhase.STOPPED,
    ):
        探测 = 替身探测("database")
        报告 = await _服务([探测], 阶段=阶段).evaluate()

        assert 探测.调用次数 == 0, f"{阶段} 阶段不得执行探测"
        assert 报告.ready is False
        项 = _查项(报告, "checks", "database")
        assert 项.status is ProbeStatus.SKIPPED


@pytest.mark.asyncio
async def test_解绑后不再执行探测() -> None:
    """解绑（资源释放前）后不再执行探测 —— 不对已释放的连接池发起探测。"""
    探测 = 替身探测("database")
    服务 = _服务([探测])
    await 服务.evaluate()
    assert 探测.调用次数 == 1

    服务.unbind()
    await 服务.evaluate()

    assert 探测.调用次数 == 1, "解绑后不得再执行探测"
