"""执行上限（``ExecutionLimits``）。

（Phase 1.0 · EA-1000-T10 · 规格 §7.4）

**由装配层从进程配置构造后注入** —— Engine **不读全局配置**
（规格 §15.3）。配置来源将来从进程级换成 ``app.*`` 表（Phase 6）时，
**不改 Engine 的构造签名**。

三类上限中，本模块承载其中两类：

* ``max_iterations`` —— 图的迭代次数上限（经 ``recursion_limit`` 传给图）；
* ``execution_timeout_seconds`` —— 单次执行的**总**超时。

第三类（单次模型调用超时）**不属于执行层** —— 它由模型实现内部承载
（``ChatModel.generate`` 的 ``timeout_seconds`` 调用参数），并由节点在
**构造期注入**（规格 §五已确认裁决 #2）。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ExecutionLimits:
    """一次 Agent 执行的上限。

    :param max_iterations: 图的最大迭代次数。
    :param execution_timeout_seconds: 单次执行的总超时（秒）。
    """

    max_iterations: int
    execution_timeout_seconds: float


__all__ = ["ExecutionLimits"]
