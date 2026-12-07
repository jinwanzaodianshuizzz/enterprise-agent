"""Worker 进程级参数（组合层）。

（Phase 2.0b · 切片 B · EA-2B0-T07 / EA-2B0-T08）

**为什么单独一个模块** —— Worker 的运行参数（实例标识、并发上限、租约时长、
心跳间隔）在**进程内只有一处定义**。抽成**不可变数据类**而不是散落在
构造函数的关键字参数里，有三个好处：

1. **取值可断言** —— 单元测试直接构造一份确定的值，不依赖环境变量；
2. **可整体传递** —— 消费循环、租约编排、心跳都读同一份参数，
   不会出现「消费按 4 并发、租约按 60 秒、心跳按 15 秒分散在三个地方」；
3. **配置来源单一化有落点** —— ``EA_WORKER_*`` 配置项由
   :func:`build_worker_options` 从**进程配置**装配成本对象（**T08** 落地）。

**默认值来自规格 §12** —— 与 ``EA_WORKER_*`` 的默认值**逐字一致**
（``max_concurrency`` 的默认值此前是 ``1``，与规格的 ``4`` 不符，
已在 T08 一并订正）。

**配置项的护栏在装配期** —— 「心跳间隔 < 租约时长 / 2」这类**跨字段**
约束不适合写成单个字段的取值范围（pydantic 做不到「拿另一个字段做上界」）；
它由 :class:`WorkerOptions` 的构造期校验承担，抛的是
:class:`~apps.agent_worker.errors.WorkerConfigurationError`
（**可分支判断**的装配期异常类型）。
"""

from __future__ import annotations

import os
import socket
from dataclasses import dataclass

from enterprise_agent.infrastructure.config.settings import Settings

from .errors import WorkerConfigurationError

__all__ = ["WorkerOptions", "build_worker_options"]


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
    max_concurrency: int = 4
    lease_ttl_seconds: float = 60.0
    heartbeat_interval_seconds: float = 15.0

    def __post_init__(self) -> None:
        """校验参数的**内在约束** —— 非法参数在构造时就暴露。

        **为什么心跳间隔必须小于租约时长的一半** —— 两次心跳之间租约就会
        过期，Worker 会在自己还活着的时候失权（规格 §12 的配置约束）。
        构造期拒绝比运行期丢消息便宜得多。

        **为什么抛的是 :class:`WorkerConfigurationError`** —— 调用方要能
        区分「配置错了」（部署问题，重跑即可）与「运行时故障」（要重试）；
        裸 ``ValueError`` 只能靠**匹配消息文本**分支，那是最脆的分法。
        该异常**继承自** ``ValueError``，既有的「参数非法」断言仍然成立。

        :raises WorkerConfigurationError: 并发上限、租约时长或心跳间隔越界。
        """
        if self.max_concurrency < 1:
            raise WorkerConfigurationError("max_concurrency 必须 ≥ 1")
        if self.lease_ttl_seconds <= 0:
            raise WorkerConfigurationError("lease_ttl_seconds 必须 > 0")
        if self.heartbeat_interval_seconds <= 0:
            raise WorkerConfigurationError("heartbeat_interval_seconds 必须 > 0")
        if self.heartbeat_interval_seconds >= self.lease_ttl_seconds / 2:
            raise WorkerConfigurationError(
                "heartbeat_interval_seconds 必须小于 lease_ttl_seconds / 2 —— "
                "否则租约会在两次心跳之间过期"
            )


def build_worker_options(settings: Settings) -> WorkerOptions:
    """从**进程配置**装配 Worker 的运行参数（组合层入口）。

    **配置项只有一个来源** —— ``EA_WORKER_*``（规格 §12）。
    本函数**不读环境变量**（配置层已读过一次），也不接受调用方传入的
    「第二套参数」—— 否则同一进程里会出现两个口径。

    **实例标识的派生规则** —— 未显式配置 ``EA_WORKER_INSTANCE_ID`` 时
    用「主机名 + 进程号」：同一台机器上跑两个 Worker 实例时标识天然不同
    （``runtime.worker.instance_id`` 是唯一键），进程重启后自然变化。

    :param settings: 进程配置（组合层构造的**那一份**）。
    :return: Worker 运行参数。
    :raises WorkerConfigurationError: 配置项越界（如心跳间隔 ≥ 租约时长 / 2）。
    """
    hostname = socket.gethostname()
    instance_id = settings.worker_instance_id or f"{hostname}-{os.getpid()}"
    return WorkerOptions(
        instance_id=instance_id,
        hostname=hostname,
        pool_type=settings.worker_pool_type,
        max_concurrency=settings.worker_max_concurrency,
        lease_ttl_seconds=settings.worker_lease_ttl_seconds,
        heartbeat_interval_seconds=settings.worker_heartbeat_interval_seconds,
    )
