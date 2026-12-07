"""Agent Worker 的**装配期**异常（组合层）。

（Phase 2.0b · 切片 B · EA-2B0-T07 / T08）

**为什么要有这一类异常** —— Worker 的启动期护栏（缺 ``EA_RABBITMQ_URL``、
心跳间隔越界）需要**可分支判断**的异常类型：调用方要能区分
「配置错了」（部署问题，重跑即可）与「运行时故障」（要重试）。

裸 ``ValueError`` 做不到这一点 —— 谁都能抛，调用方只能靠**匹配消息文本**
来分支，那正是最脆的分法。
"""

from __future__ import annotations

__all__ = ["WorkerConfigurationError"]


class WorkerConfigurationError(ValueError):
    """Worker 的进程配置不满足启动前提。

    **属于配置错误（进程级）**，不是运行期错误 —— 配置不对时应当在
    **启动阶段**就暴露，而不是等到第一条消息投递时才炸。
    """
