"""Tool Worker 入口 —— 长耗时异步工具执行进程。

消费长耗时工具调用的任务队列，在 Tool Executor 的权限校验、审批与幂等控制下
执行工具，并回写工具执行记录。

工具执行必须经过统一权限校验（Application Permission / Tool Executor Permission /
Target Business System Permission 三层）；高风险操作须经 Approval Manager 审批，
审批通过后需重新校验身份、权限与参数。
"""
