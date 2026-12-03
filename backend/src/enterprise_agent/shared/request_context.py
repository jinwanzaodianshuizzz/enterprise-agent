"""跨层请求上下文（Phase 0.5E-01 · EA-05E01-T01）。

**为什么需要**：``request_id`` 原本只活在 HTTP 接入层的
``scope["state"]`` 里 —— 路由函数靠 ``Request`` 对象能取到，但服务层、
工具层拿不到，也没有机制让一条普通业务日志自动带上它。本模块提供
**贯穿接入层 → 服务层 → 工具层**的最小载体。

**为什么用 ``contextvars.ContextVar``**（Spec D6）：

* 异步请求内**按 Task 隔离** —— 并发请求互不串扰；
* **不改函数签名**即可在任意深度读取 —— 领域逻辑可以写成与 HTTP 无关的形式；
* 生命周期用 **token 精确控制** —— ``reset(token)`` 还原的是「绑定前的那个值」，
  嵌套绑定后内层解绑不会抹掉外层的上下文；
* **标准库**，零新增依赖。

**为什么不放 ``application/``**（Spec D7）：日志 Filter 在**基础设施层**，
它必须能读到上下文 —— 放 ``application/`` 会让基础设施层反向依赖接入层，
违反分层依赖方向。故与 ``shared/utils/ids.py`` 同源，归 ``shared/``。

**刻意不承载**（Spec D9）：请求头、请求体、query string、Cookie、用户身份、
租户、角色。前几项可能含凭据，放进上下文等于把敏感值复制到日志与错误处理
路径上；后几项属认证阶段的能力，不在本次范围。

**边界**：本模块只放具体数据类与函数，**不定义 Protocol / ABC** ——
``shared/`` 不是所有协议接口的默认存放位置（跨层窄接口归
``runtime/ports/``）。
"""

from __future__ import annotations

import contextvars
from dataclasses import dataclass
from typing import Final

__all__ = [
    "RequestContext",
    "bind_request_context",
    "current_request_context",
    "current_request_id",
    "reset_request_context",
]


@dataclass(frozen=True)
class RequestContext:
    """一次请求的**不可变**上下文。

    不可变是刻意的：上下文在整条请求链路上被多处读取，一处误改就会让
    日志、错误信封与响应头三处的 ``request_id`` 悄悄对不上。

    字段集合是**契约**（Spec D9），不是实现细节 —— 多一个字段就意味着
    敏感数据或越界能力被复制进了跨层上下文。

    :param request_id: 请求追踪 ID —— 串联锚点。
    :param method: HTTP 方法，便于服务层日志自描述。
    :param path: 请求路径（**不含 query string** —— query 常含 token）。
    :param client_host: ASGI 作用域的对端地址；ASGI 未提供时为 ``None``。
        **不解析** ``X-Forwarded-For`` / ``X-Real-IP`` —— 代理头可被客户端
        任意伪造（Spec D10）。当前阶段该字段只作上下文信息，不参与任何判定。
    """

    request_id: str
    method: str
    path: str
    client_host: str | None = None


#: 当前请求上下文 —— 按 Task 隔离，并发请求互不串扰。
_context_var: Final[contextvars.ContextVar[RequestContext | None]] = (
    contextvars.ContextVar("enterprise_agent_request_context", default=None)
)


def bind_request_context(context: RequestContext) -> contextvars.Token[RequestContext | None]:
    """把上下文绑定到当前执行上下文。

    :param context: 要绑定的上下文。
    :return: 可传给 :func:`reset_request_context` 的 token。
    """
    return _context_var.set(context)


def reset_request_context(token: contextvars.Token[RequestContext | None]) -> None:
    """按 token 精确还原上下文。

    **用 token 而非「置空」**：置空会把外层正在使用的上下文一并抹掉 ——
    内层解绑后外层读不到自己的上下文，请求链路就断了。token 还原的是
    「绑定前的那个值」。

    :param token: :func:`bind_request_context` 返回的 token。
    """
    _context_var.reset(token)


def current_request_context() -> RequestContext | None:
    """取出当前上下文；没有请求在处理中时返回 ``None``。

    读取入口**不抛异常**：服务层代码可能跑在请求之外（启动任务、定时任务），
    那时读不到上下文是正常状态，不该让业务逻辑崩掉。
    """
    return _context_var.get()


def current_request_id() -> str | None:
    """取出当前请求 ID；没有上下文时返回 ``None``。

    给「只需要 ID、不需要其余字段」的调用方用 —— 它是服务层最常见的诉求。

    .. note::
       **与 ``deps.get_request_id()`` 的空值口径刻意不同**：后者是 HTTP
       接入层的既有契约（``scope["state"]`` 里取不到时返回空串），因为错误
       信封的 ``request_id`` 字段恒为字符串、不允许缺失；本模块是**跨层**
       载体，「没有请求在处理中」是正常状态（启动任务、定时任务也会跑业务
       代码），用 ``None`` 才能与「上下文存在但 ID 为空」区分开。

       判断「当前是否在请求中」请用 :func:`current_request_context` ——
       它是唯一的**存在性**判据。
    """
    context = _context_var.get()
    return context.request_id if context is not None else None
