"""跨层异常日志标记（Phase 0.5E-01 · EA-05E01-T04）。

**为什么需要**：同一个未预期异常会被记录**两次** —— 应用层错误边界记一条
（含堆栈与 ``request_id``），uvicorn 的 ``run_asgi`` 再无条件记一条
"Exception in ASGI application"。排障时会被误判成「发生了两次故障」，
真正的第一条又常常被淹没在噪声里。

**为什么用属性标记而不是集合**：标记必须随**异常对象**走 —— 异常向上抛
的是**同一个实例**，任何按调用栈或按消息匹配的做法都会失配。异常实例自带
``__dict__``，在其上打一个私有属性是最直接、也最不会引入生命周期管理的
载体。

（曾考虑用 ``WeakSet`` 承载被标记的异常，但**内置异常实例不支持弱引用**
—— ``weakref.ref(RuntimeError())`` 直接抛 ``TypeError`` —— 无法作为通用
方案。）

**边界**：本模块**只管标记**：不做日志输出、不过滤记录、不吞异常。
过滤由基础设施层负责（见
:mod:`enterprise_agent.infrastructure.logging.already_logged`），标记与过滤
分处两层，是为了让「谁记录过」这一事实留在跨层通用类型里，而不绑定到
具体的日志实现。
"""

from __future__ import annotations

__all__ = ["is_exception_logged", "mark_exception_logged"]

#: 打在异常对象上的私有属性名 —— 刻意带前缀，避免与业务属性撞名。
_LOGGED_MARKER_ATTR = "_enterprise_agent_logged"


def mark_exception_logged(exc: BaseException) -> bool:
    """标记「该异常已被应用层记录过」。

    :param exc: 已被记录（堆栈已落日志）的异常对象。
    :return: 标记是否成功写入。异常类若不允许设置属性（``__slots__``
        且不含 ``__dict__``）则返回 ``False`` —— 此时该异常仍会被 uvicorn
        重复记录一次，属于**降级**而非丢日志。
    """
    try:
        setattr(exc, _LOGGED_MARKER_ATTR, True)
    except (AttributeError, TypeError):
        return False
    return True


def is_exception_logged(exc: BaseException) -> bool:
    """判断该异常是否已被应用层记录过。

    :param exc: 待判断的异常对象。
    :return: 已标记返回 ``True``；未标记（或根本不是异常）返回 ``False``。
    """
    return getattr(exc, _LOGGED_MARKER_ATTR, False) is True
