"""Runtime Ports —— Harness 与 Runtime 之间的唯一依赖通道。

窄接口统一定义于此，由 **Runtime 提供实现**，Harness 只依赖接口、不依赖 Runtime
内部实现。Runtime 内部模块之间、Runtime 与 Harness 之间的直接跨层 import 均不允许。

Runtime 提供的受控接口在必要时校验 ``fencing_token``：过期 Worker 不得继续写入
Runtime 状态或产生有效的执行副作用。

注意：本目录只放跨层窄接口，不放 Runtime 内部实现；Runtime 内部模块应放在
``runtime`` 下的对应子模块（session / task / run / worker / scheduler / lease /
recovery / checkpoint / event）。
"""

from enterprise_agent.runtime.ports.checkpoint_port import (
    CheckpointReferenceError,
    CheckpointReferenceReason,
    CheckpointRefInfo,
    CheckpointRefPort,
)
from enterprise_agent.runtime.ports.event_port import EventInfo, EventPort

__all__ = [
    "CheckpointRefInfo",
    "CheckpointRefPort",
    "CheckpointReferenceError",
    "CheckpointReferenceReason",
    "EventInfo",
    "EventPort",
]
