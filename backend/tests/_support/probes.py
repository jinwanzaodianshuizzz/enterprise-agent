"""测试替身：依赖探测协议（``DependencyProbe``）的可控实现。

**替身纪律**（``enterprise-backend-testing`` §4）：这里替身的**只有本系统
自己的协议实现** —— 用来观测执行次数、制造失败 / 超时场景。
**外部系统的行为不在这里伪造**：PostgreSQL / Redis 的真实行为一律
打到 ``compose.test.yaml`` 起的独立测试实例上。

放在 ``tests/_support/`` 下是因为**多个测试文件都要用**——
各写各的会出现「同一个协议、两套替身」，改协议时只改一半。
"""

from __future__ import annotations

from enterprise_agent.infrastructure.health.contracts import ProbeResult, ProbeStatus


class 计数探测:
    """记录执行次数的替身探测。

    :param 名字: 依赖标识（``database`` / ``redis`` …）。
    :param 关键: 是否关键依赖（``critical``）。
    :param 结果: 探测返回的结果；``None`` 表示 ``ok``。
    """

    def __init__(
        self,
        名字: str,
        *,
        关键: bool = True,
        结果: ProbeResult | None = None,
    ) -> None:
        self._名字 = 名字
        self._关键 = 关键
        self._结果 = 结果 if 结果 is not None else ProbeResult(status=ProbeStatus.OK)
        #: 实际执行次数 —— 缓存与并发合并的断言依据。
        self.调用次数 = 0

    @property
    def name(self) -> str:
        """依赖标识。"""
        return self._名字

    @property
    def critical(self) -> bool:
        """是否关键依赖。"""
        return self._关键

    async def check(self) -> ProbeResult:
        """执行一次探测 —— 只计数，不产生任何外部访问。"""
        self.调用次数 += 1
        return self._结果


__all__ = ["计数探测"]
