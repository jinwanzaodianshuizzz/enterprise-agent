"""丢弃「已被应用层记录过」的 uvicorn 异常记录（Phase 0.5E-01 · EA-05E01-T04）。

**要解决的问题**：同一个未预期异常会被记录两次 —— 应用层错误边界记一条
（含堆栈与 ``request_id``），uvicorn 的 ``run_asgi`` 再无条件记一条
"Exception in ASGI application"。同一次故障出现两条记录，排障时会被误判
成「发生了两次故障」。

**解法**：应用层记录后给异常对象打「已记录」标记（标记原语在
``shared/exceptions/``），本过滤器遇到**带标记**的异常记录直接丢弃；
**不带标记**的（未经过错误边界，例如 CORS 层或中间件自身抛出的）**照常
保留** —— 绝不丢日志。

**为什么挂在记录器上而不是 Handler 上**：uvicorn 的
``logger.error(msg, exc_info=exc)`` 是**直接**打在 ``uvicorn.error``
记录器上的，记录器级过滤器在记录抵达 Handler 之前就生效；挂在 Handler
上只对「已经传播到根记录器」的记录起作用。

**只处理异常记录**：不带异常信息的普通日志（哪怕是 ERROR 级）一律放行。
"""

from __future__ import annotations

import logging

from enterprise_agent.shared.exceptions import is_exception_logged

__all__ = ["AlreadyLoggedExceptionFilter"]


def _extract_exception(record: logging.LogRecord) -> BaseException | None:
    """从日志记录里取出它携带的异常对象。

    ``logging`` 会把「异常实例」归一化成 ``(类型, 实例, 堆栈)`` 三元组
    存进 ``record.exc_info`` —— uvicorn 的 ``exc_info=exc`` 走的正是这条
    路径。取不到异常时返回 ``None``。
    """
    exc_info = record.exc_info
    if isinstance(exc_info, tuple) and len(exc_info) == 3:
        exception = exc_info[1]
        if isinstance(exception, BaseException):
            return exception
    return None


class AlreadyLoggedExceptionFilter(logging.Filter):
    """丢弃「已被应用层记录过」的异常记录。"""

    def filter(self, record: logging.LogRecord) -> bool:
        """返回 ``False`` 表示丢弃该记录，返回 ``True`` 表示放行。

        只有**带标记的异常记录**会被丢弃；其余记录（含普通日志、
        未经过错误边界的异常）一律放行。
        """
        exception = _extract_exception(record)
        if exception is None:
            return True
        return not is_exception_logged(exception)
