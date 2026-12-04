"""健康状态编排与就绪判定（Infrastructure Layer · 规格 §7 / §5）。

**一个接缝**（规格 §10.1）：判定逻辑与缓存合并逻辑集中在
:class:`HealthService` 这一个对象上 —— 端点测试与单元测试打的是
**同一套判定代码**，不出现「端点一套逻辑、单测另一套逻辑」。

**判定公式**（规格 §5.1，三条同时成立才就绪）::

    ready = (进程阶段 == SERVING)
        AND (所有关键依赖的探测结果 != failed)
        AND (所有关键资源的状态 != RELEASED)

**「未启用」不等于「失败」**：关键依赖未配置（部署形态）→ 探测结果
``skipped`` → **不阻断就绪**。「是否必需」由启动期配置校验兑现，
「此刻是否可用」由探测兑现 —— 两者不重叠。

**缓存与并发合并**（规格 §7.3）：

* **成功与失败都缓存** —— 故障期间探针不反复打远端，
  避免「用健康检查给故障依赖做持续压测」；
* **并发合并** —— 同一依赖的并发探测合并为一次实际执行；
* **拉取式失效** —— 下一个请求触发重探测，**不引入后台定时任务**
  （不新增线程 / 定时器，无额外资源面）。
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from enterprise_agent.infrastructure.health.contracts import (
    DependencyProbe,
    ProbeReason,
    ProbeResult,
    ProbeStatus,
    classify_reason,
)
from enterprise_agent.infrastructure.lifecycle import (
    ManagedResource,
    ProcessPhase,
    ResourceState,
)

logger = logging.getLogger(__name__)

#: 配置检查项的名称 —— 响应里恒存在（规格 §8.3）。
CONFIGURATION_CHECK_NAME = "configuration"


@dataclass(frozen=True, slots=True)
class CheckItem:
    """就绪报告中的一个检查项。

    :param name: 依赖标识（``configuration`` / ``database`` / ``redis``）。
    :param status: 项级状态。
    :param critical: 是否关键依赖。
    :param reason: 归一化原因 —— 仅失败时有值。
    :param latency_ms: **本次探测的耗时**（毫秒）—— 由**探测实现自己测量**
        （它才知道超时边界在哪、超时发生在哪一步）；判定内核只在探测实现
        **违反契约抛异常**的兜底路径上补测耗时。``skipped`` 时为 ``0``。
    :param is_probe: 是否来自**依赖探测**。

        ``configuration`` 项**不是**探测结果 —— 它没有探测耗时，
        响应里只含 ``name`` / ``status``（规格 §8.2 的示例形态）。
        这个标志让响应映射**按数据拼装**，而不是按名字硬编码。
    """

    name: str
    status: ProbeStatus
    critical: bool
    reason: ProbeReason | None = None
    latency_ms: int = 0
    is_probe: bool = True


@dataclass(frozen=True, slots=True)
class HealthReport:
    """一次就绪判定的完整结果。

    :param ready: 是否可以接业务流量。
    :param phase: 判定时的进程阶段。
    :param checks: **判定项** —— 每一项都参与 200 / 503 判定。
    :param optional: **非判定项** —— 可选依赖的状态，不参与判定。
    """

    ready: bool
    phase: ProcessPhase
    checks: tuple[CheckItem, ...]
    optional: tuple[CheckItem, ...]


@dataclass(frozen=True, slots=True)
class _CacheEntry:
    """缓存条目 —— 结果 + 到期时刻（单调时钟秒）。"""

    result: ProbeResult
    expires_at: float


class HealthService:
    """就绪判定与探测结果编排。

    **不知道具体依赖是谁**：探测实现由装配层注入
    （:meth:`bind`），判定内核只认 :class:`DependencyProbe` 协议。

    **绑定与解绑**：探测只在资源建立之后、释放之前有意义 ——
    ``bind`` 在 lifespan 中装配探测实现，``unbind`` 在释放之前调用。
    解绑同时**清空缓存** —— 否则进程重启后可能复用上一次运行的探测结果。

    **超时边界只有一处**（规格 §6.1「有超时」）：由**探测实现内部**的
    :func:`~enterprise_agent.infrastructure.health.contracts.execute_probe`
    用 ``asyncio.timeout()`` 包裹**整次探测**（票面 T05 / T06 §5）。
    判定内核**不再套第二层超时** —— 两层同值超时会互相掩盖，
    且只有探测实现自己知道超时后该如何释放资源
    （如 SQLAlchemy 的 ``async with engine.connect()`` 退出路径）。
    判定内核保留的是**异常兜底**：探测实现违反契约抛出原始异常时，
    一律归一化为失败原因，绝不外抛（规格 §13.6）。

    **失败日志只记一处**（规格 §8.4）：依赖名、归一化原因、异常类型名、
    阶段 —— **不含异常原文**（原文含 host / user / 库名）。
    """

    def __init__(
        self,
        *,
        phase_provider: Callable[[], ProcessPhase],
        cache_ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """构造健康服务。

        :param phase_provider: 提供当前进程阶段的回调。
        :param cache_ttl_seconds: 探测结果缓存 TTL（秒）；``0`` 表示不缓存。
        :param clock: **缓存到期判定**用的单调时钟 —— 便于测试注入。
            探测耗时另有自己的测量（见 :meth:`_execute`）—— 两件事
            不共用一个时钟，否则测试注入假时钟会把耗时也算成假值。
        """
        self._phase_provider = phase_provider
        self._cache_ttl_seconds = cache_ttl_seconds
        self._clock = clock
        self._probes: tuple[DependencyProbe, ...] = ()
        self._resources: tuple[ManagedResource, ...] = ()
        self._cache: dict[str, _CacheEntry] = {}
        #: **在途探测任务** —— 按依赖名索引，实现并发合并（与 TTL 缓存无关）。
        self._inflight: dict[str, asyncio.Task[ProbeResult]] = {}

    # —— 装配 ------------------------------------------------------------

    def bind(
        self,
        probes: Sequence[DependencyProbe],
        resources: Sequence[ManagedResource],
    ) -> None:
        """绑定探测实现与资源集合（资源建立完成后调用）。

        绑定会**清空缓存** —— 换了依赖实现或换了资源，旧的探测结果不再有效。
        在途探测一并取消 —— 它们跑的是旧绑定。
        """
        self._cancel_inflight()
        self._probes = tuple(probes)
        self._resources = tuple(resources)
        self._cache.clear()

    def unbind(self) -> None:
        """解绑探测实现与资源集合（资源释放前调用）。

        解绑后**不再执行任何探测** —— 对已释放的连接池发起探测
        既无意义也危险。在途探测一并取消。
        """
        self._cancel_inflight()
        self._probes = ()
        self._resources = ()
        self._cache.clear()

    def _cancel_inflight(self) -> None:
        """取消全部在途探测任务。"""
        for task in self._inflight.values():
            task.cancel()
        self._inflight.clear()

    # —— 判定 ------------------------------------------------------------

    async def evaluate(self) -> HealthReport:
        """执行一次就绪判定。

        :return: 就绪报告 —— 判定项与非判定项分区呈现。
        """
        phase = self._phase_provider()
        checks: list[CheckItem] = [
            CheckItem(
                name=CONFIGURATION_CHECK_NAME,
                status=ProbeStatus.OK,
                critical=True,
                is_probe=False,
            )
        ]
        optional: list[CheckItem] = []

        released_names = self._released_resource_names()

        for probe in self._probes:
            item = await self._evaluate_probe(probe, phase, released_names)
            if probe.critical:
                checks.append(item)
            else:
                optional.append(item)

        critical_names = {probe.name for probe in self._probes if probe.critical}
        ready = (
            phase is ProcessPhase.SERVING
            and all(item.status is not ProbeStatus.FAILED for item in checks)
            and not (released_names & critical_names)
        )
        return HealthReport(
            ready=ready,
            phase=phase,
            checks=tuple(checks),
            optional=tuple(optional),
        )

    async def _evaluate_probe(
        self,
        probe: DependencyProbe,
        phase: ProcessPhase,
        released_names: frozenset[str],
    ) -> CheckItem:
        """判定单个依赖并产出检查项。

        **阶段联动**（规格 §7.3）：进程不在 ``SERVING`` 时**不执行任何探测**
        —— 资源可能已释放，此时发起探测既无意义也可能抛异常。
        """
        if phase is not ProcessPhase.SERVING:
            return CheckItem(
                name=probe.name,
                status=ProbeStatus.SKIPPED,
                critical=probe.critical,
                latency_ms=0,
            )

        result = await self._probe(probe)
        item = CheckItem(
            name=probe.name,
            status=result.status,
            critical=probe.critical,
            reason=result.reason,
            latency_ms=result.latency_ms,
        )
        if probe.critical and probe.name in released_names:
            # 资源曾建立却已被释放 —— 比「连不上」更严重（规格 §5.1 第三条款）。
            item = replace(
                item, status=ProbeStatus.FAILED, reason=ProbeReason.NOT_READY
            )
        if item.status is ProbeStatus.FAILED:
            # **失败日志只记这一处**（规格 §8.4）：依赖名、归一化原因、
            # 异常类型名、阶段。**不含异常原文** —— 原文带 host / user / 库名。
            # ``request_id`` 由日志过滤器按当前请求上下文补写。
            logger.warning(
                "依赖探测失败：依赖=%s 原因=%s 异常类型=%s 阶段=%s",
                item.name,
                item.reason.value if item.reason is not None else "未知",
                result.error_type or "无",
                phase.value,
            )
        return item

    def _released_resource_names(self) -> frozenset[str]:
        """当前**已释放**的资源名集合。

        **一次判定只算一次** —— 资源状态在一次判定内不得中途变化，
        否则「逐项判定」与「总判定」会看到不同的状态。
        """
        return frozenset(
            resource.name
            for resource in self._resources
            if resource.state is ResourceState.RELEASED
        )

    # —— 探测执行（缓存 + 并发合并）----------------------------------------

    async def _probe(self, probe: DependencyProbe) -> ProbeResult:
        """执行探测 —— 命中缓存则复用，否则执行一次并写入缓存。

        **并发合并与缓存是两条独立机制**（规格 §7.3 / ADR-0025 D6）：

        * **结果缓存**（TTL）—— 跨请求复用同一结果，控制远端往返频率；
        * **并发合并**（in-flight）—— 同一依赖的并发探测合并为**一次**
          实际执行，后到者等待并复用同一结果。

        **两者不得互相依赖**：早期实现用「按依赖名加锁 + 锁内二次查缓存」
        实现并发合并 —— TTL 为 0 时缓存永不写入，合并随之失效，
        一批并发请求会退化成 N 次实际执行（故障期探针变成压测源）。
        现在并发合并由**在途任务表**承担，与 TTL 是否开启无关。
        """
        cached = self._cache.get(probe.name)
        if cached is not None and cached.expires_at > self._clock():
            return cached.result

        task = self._inflight.get(probe.name)
        if task is None or task.done():
            task = asyncio.create_task(self._run_probe(probe))
            self._inflight[probe.name] = task
            task.add_done_callback(
                functools.partial(self._drop_inflight, probe.name)
            )
        # **shield**：一个等待者被取消**不得**取消共享的探测 ——
        # 否则先到的请求一取消，后到的请求就丢了这次结果。
        return await asyncio.shield(task)

    async def _run_probe(self, probe: DependencyProbe) -> ProbeResult:
        """执行一次探测并写入缓存 —— 供在途任务调用。"""
        result = await self._execute(probe)
        if self._cache_ttl_seconds > 0:
            self._cache[probe.name] = _CacheEntry(
                result=result, expires_at=self._clock() + self._cache_ttl_seconds
            )
        return result

    def _drop_inflight(self, name: str, task: asyncio.Task[ProbeResult]) -> None:
        """移除已完成的在途任务（只移除**自己**那一个）。

        **签名适配 ``add_done_callback``** —— 回调只传任务本身，
        依赖名由 :func:`functools.partial` 预先绑定。
        """
        if self._inflight.get(name) is task:
            del self._inflight[name]

    async def _execute(self, probe: DependencyProbe) -> ProbeResult:
        """执行一次探测 —— **兜底归一化**在此。

        **超时边界不在本层**（规格 §6.3 / 票面 T05 / T06 §5）：
        探测实现自己用 ``asyncio.timeout()`` 包裹整次探测 ——
        只有探测实现自己知道超时后该如何释放资源。

        本层只保留**兜底**：探测实现**违反契约**抛出原始异常时，
        一律归一化为失败原因，绝不外抛（规格 §13.6）。
        正常路径下探测结果**原样透传**（含探测实现自测的耗时）。
        """
        started_at = time.monotonic()
        try:
            return await probe.check()
        except Exception as error:  # 兜底归一化，不外抛
            reason = classify_reason(error)
            elapsed_ms = int((time.monotonic() - started_at) * 1000)
            return ProbeResult(
                status=ProbeStatus.FAILED,
                reason=reason,
                latency_ms=elapsed_ms,
                error_type=type(error).__name__,
            )


__all__ = [
    "CONFIGURATION_CHECK_NAME",
    "CheckItem",
    "HealthReport",
    "HealthService",
]
