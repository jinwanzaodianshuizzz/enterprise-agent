"""组合层的**进程生命周期辅助单元**（信号处理）。

（Phase 2.0d · 切片 D · EA-2D0-T08 / T09 —— 由三个进程入口的重复实现抽出）

**这个模块解决什么** —— Agent Worker / Scheduler / Maintenance Worker
三个进程入口都需要**同一件事**：把 ``SIGTERM`` / ``SIGINT`` 接到一个
``asyncio.Event`` 上，收到即**优雅停机**。

**为什么抽出来** —— 三份**逐字相同**的实现意味着三处独立的修改点：
修一处忘另一处 ⇒ 某个进程的停机行为**与其余两个不一致**，
而这种不一致只在**真停机**时才暴露（正是最不该出岔子的时刻）。
**停机语义只有一处** —— 与「消息端口的确认语义只有一处」是同一条纪律。

**为什么落在组合层（``apps/``）** —— 信号处理是**宿主进程**的职责：
它既不属于 Runtime（Runtime 不管进程信号），也不属于基础设施层
（基础设施层不 import ``asyncio`` 的事件循环）。
"""

from __future__ import annotations

import asyncio
import logging
import signal

logger = logging.getLogger(__name__)

__all__ = ["install_signal_handlers"]


def install_signal_handlers(stop: asyncio.Event) -> None:
    """把 ``SIGTERM`` / ``SIGINT`` 接到停机信号上。

    **只在 Unix 上装** —— Windows 没有 ``add_signal_handler``；
    那里退回到默认的键盘中断行为（``asyncio.run`` 会抛
    ``KeyboardInterrupt``，由各入口的 ``main`` 兜住）。

    **装不上只记日志、不抛** —— 信号注册失败**不该**让进程起不来
    （容器编排里停机信号也可能压根没送来）；
    此时进程仍可被 ``SIGKILL`` 收掉。

    :param stop: 停机信号（收到信号即置位）。
    """
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # pragma: no cover —— 非 Unix
            logger.warning("无法注册信号处理：%s", sig)
