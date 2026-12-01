"""Agent Worker 入口 —— 跨层边界上的宿主进程。

承担 Runtime 职责：从 RabbitMQ 领取任务、管理 Lease 与 Heartbeat、更新状态、
ACK 消息；并在内部装配 Harness 的 Agent Engine 后调用其执行。

Agent Worker **不直接操作** ``runtime.execution_checkpoint_ref``，只通过 Runtime
受控接口间接生效。过期 Worker（fencing_token 失效）不得继续写入 Runtime 状态
或产生有效的执行副作用。

依赖方向：Worker 是组合层，负责完成 Runtime 与 Harness 的依赖注入；不得描述为
Runtime 反向依赖 Harness。
"""
