"""Runtime 层 Worker 子包 —— ``runtime.worker`` / ``runtime.worker_lease``。

职责：Worker 注册信息（池类型、实例标识、心跳）与**任务租约**。
租约携带 ``fencing_token``，过期 Worker 不得继续写入 Runtime 状态
或产生有效的执行副作用（CLAUDE.md §5.9）。

边界：只做数据映射；Lease 生成、续租与校验属 Runtime 层，
Worker 进程生命周期属 Runtime 层 Worker Pool。
"""
