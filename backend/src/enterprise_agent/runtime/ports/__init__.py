"""Runtime Ports —— 跨层窄接口的**唯一**定义处。

窄接口统一定义于此，由 **Runtime 提供实现**，调用方只依赖接口、不依赖 Runtime
内部实现。Runtime 内部模块之间、Runtime 与 Harness 之间的直接跨层 import 均不允许。

Runtime 提供的受控接口在必要时校验 ``fencing_token``：过期 Worker 不得继续写入
Runtime 状态或产生有效的执行副作用。

**本目录里的端口分属两条通道**（两者都是「跨层窄接口」，但**服务对象**不同）：

| 端口 | 通道 | 服务对象 |
|---|---|---|
| ``CheckpointRefPort`` / ``EventPort`` | Harness ↔ Runtime | **Harness**（上报执行进度） |
| ``MessagePort`` | Runtime ↔ 组合层 | **组合层**（Agent Worker 收发队列消息） |

**为什么 MQ 端口不服务 Harness** —— 消息契约与队列拓扑是**投递通道**的事，
Harness 不该看见（ADR-0034 D1 的同源理由：不让 Harness 看见它不需要看见的东西）。
它放在本目录是因为**它是跨层窄接口**，而不是因为它属于 Harness 通道。

注意：本目录只放跨层窄接口，不放 Runtime 内部实现；Runtime 内部模块应放在
``runtime`` 下的对应子模块（session / task / run / worker / scheduler / lease /
recovery / checkpoint / event / messaging）。
"""

from enterprise_agent.runtime.ports.checkpoint_port import (
    CheckpointReferenceError,
    CheckpointReferenceReason,
    CheckpointRefInfo,
    CheckpointRefPort,
)
from enterprise_agent.runtime.ports.event_port import EventInfo, EventPort
from enterprise_agent.runtime.ports.messaging_port import (
    MessageHandler,
    MessagePort,
    ReceivedMessage,
)

__all__ = [
    "CheckpointRefInfo",
    "CheckpointRefPort",
    "CheckpointReferenceError",
    "CheckpointReferenceReason",
    "EventInfo",
    "EventPort",
    "MessageHandler",
    "MessagePort",
    "ReceivedMessage",
]
