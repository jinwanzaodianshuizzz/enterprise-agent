"""Worker 进程级参数（组合层）。

（Phase 2.0b · 切片 B · EA-2B0-T07）

**为什么单独一个模块** —— Worker 的运行参数（实例标识、并发上限、租约时长、
心跳间隔）在**进程内只有一处定义**。抽成**不可变数据类**而不是散落在
构造函数的关键字参数里，有三个好处：

1. **取值可断言** —— 单元测试直接构造一份确定的值，不依赖环境变量；
2. **可整体传递** —— 消费循环、租约编排、心跳都读同一份参数，
   不会出现「消费按 4 并发、租约按 60 秒、心跳按 15 秒分散在三个地方」；
3. **配置来源单一化有落点** —— ``EA_WORKER_*`` 配置项由
   **T08** 从进程配置装配成本对象；在此之前，代码里只有**默认值**，
   没有第二个配置来源。

**默认值来自规格 §12** —— 与 ``EA_WORKER_*`` 的默认值**逐字一致**，
因此 T08 装配配置项时不需要改动任何行为。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["WorkerOptions"]


@dataclass(frozen=True)
class WorkerOptions:
    """Worker 进程的运行参数（**不可变**）。

    :param instance_id: 进程实例标识 —— ``runtime.worker.instance_id``
        （该列唯一）；进程重启后用同一个值就能找回自己的 Worker 行。
    :param hostname: 主机名；可空（落进 ``runtime.worker.hostname``）。
    :param pool_type: Worker 池类型（``agent`` / ``tool`` / ``rag`` /
        ``maintenance``）。
    :param max_concurrency: 单进程同时处理的消息条数上限。
    :param lease_ttl_seconds: 租约时长（秒）—— 超过这个时长未续租即失权。
    :param heartbeat_interval_seconds: 进程级心跳间隔（秒）。
    """

    instance_id: str
    hostname: str | None = None
    pool_type: str = "agent"
    max_concurrency: int = 1
    lease_ttl_seconds: float = 60.0
    heartbeat_interval_seconds: float = 15.0

    def __post_init__(self) -> None:
        """校验参数的**内在约束** —— 非法参数在构造时就暴露。

        **为什么心跳间隔必须小于租约时长的一半** —— 两次心跳之间租约就会
        过期，Worker 会在自己还活着的时候失权（规格 §12 的配置约束）。
        构造期拒绝比运行期丢消息便宜得多。

        :raises ValueError: 并发上限、租约时长或心跳间隔越界。
        """
        if self.max_concurrency < 1:
            raise ValueError("max_concurrency 必须 ≥ 1")
        if self.lease_ttl_seconds <= 0:
            raise ValueError("lease_ttl_seconds 必须 > 0")
        if self.heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat_interval_seconds 必须 > 0")
        if self.heartbeat_interval_seconds >= self.lease_ttl_seconds / 2:
            raise ValueError(
                "heartbeat_interval_seconds 必须小于 lease_ttl_seconds / 2 —— "
                "否则租约会在两次心跳之间过期"
            )
