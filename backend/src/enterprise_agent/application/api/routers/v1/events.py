"""任务事件流的 SSE 端点（Phase 2.0c · 切片 C · EA-2C0-T05 · 规格 §11）。

**一个端点** —— ``GET /sessions/{session_id}/tasks/{task_id}/events``：

* 鉴权（身份由服务端从 Bearer 令牌解析）；
* 可见性校验（不可见 → **404**，**不是** SSE）；
* 转成 ``text/event-stream`` 响应。

**错误路径不返回 SSE** —— 鉴权失败走**既有 JSON 错误信封**（404），
**不**以 ``text/event-stream`` 的形式吐错误：客户端拿到一段错误帧
没法判断「这是错误还是事件」。

**为什么令牌走 header 而不是 query** —— ``?token=`` 会让令牌进 URL →
进 Nginx access log → 泄漏（ADR-0042 D14）。原生 ``EventSource``
也不能带 header —— 所以前端用 ``fetch`` + ``ReadableStream`` 手写解析。

**``Last-Event-ID`` 只认整数** —— 非整数按「不带」处理，**不报错**
（规格 D5）：客户端 bug 不该让服务端 500。

**路由只做三件事**（CLAUDE.md §6.1）：鉴权 → 取依赖 → 转响应。
**无业务编排** —— 事件拉取在服务层。
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header
from fastapi.responses import StreamingResponse

from enterprise_agent.application.api.deps import (
    get_bearer_token,
    get_event_stream_service,
)
from enterprise_agent.application.services.event_stream_service import EventStreamService

router = APIRouter(tags=["v1"])

#: SSE 的**媒体类型**。
#:
#: Starlette 会给 ``text/*`` 自动补上 ``; charset=utf-8``。
SSE_MEDIA_TYPE = "text/event-stream"

#: SSE 响应的**固定头**。
#:
#: * ``Cache-Control: no-cache`` —— 事件流**不可缓存**；
#: * ``Connection: keep-alive`` —— 长连接；
#: * ``X-Accel-Buffering: no`` —— **关闭反向代理的响应缓冲**，
#:   否则 Nginx 会把帧攒起来一次性吐给浏览器，流式就没了（规格 §11.1）。
SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@router.get(
    "/sessions/{session_id}/tasks/{task_id}/events",
    summary="订阅任务事件流",
    response_description="text/event-stream 事件流",
)
async def stream_task_events(
    session_id: uuid.UUID,
    task_id: uuid.UUID,
    # **B008 豁免**：``Depends(...)`` 是 FastAPI 的标准依赖注入写法。
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    bearer_token: str | None = Depends(get_bearer_token),
    service: EventStreamService = Depends(get_event_stream_service),  # noqa: B008
) -> StreamingResponse:
    """订阅某个 Task 的执行事件流。

    **成功（200）**：``text/event-stream`` —— 帧格式::

        id: 7
        event: MESSAGE_COMPLETED
        data: {"task_id":"...","seq":7,...}

    **失败**：统一错误信封（**不是** SSE）——
    ``404`` ``RESOURCE_NOT_FOUND``（会话或 Task 对当前身份不可见）。
    """
    # —— **先鉴权，再开流** ——
    # 不可见 ⇒ 404（JSON 信封）；**绝不**以 SSE 的形式吐错误。
    await service.authorize(
        bearer_token=bearer_token,
        session_id=session_id,
        task_id=task_id,
    )

    return StreamingResponse(
        service.stream(task_id=task_id, after_seq=_parse_last_event_id(last_event_id)),
        media_type=SSE_MEDIA_TYPE,
        headers=dict(SSE_HEADERS),
    )


def _parse_last_event_id(value: str | None) -> int:
    """解析 ``Last-Event-ID`` —— **非法按「不带」处理**（规格 D5）。

    **为什么非法不报错** —— 这是**客户端**的字段；客户端有 bug 不该让
    服务端返回 500。「按不带处理」（从 ``seq = 0`` 起补发）最坏只是
    多推几帧历史事件。

    :param value: 请求头原值；可空。
    :return: 游标；不可用时返回 ``0``。
    """
    if value is None:
        return 0
    try:
        parsed = int(value.strip())
    except (AttributeError, TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


__all__ = [
    "SSE_HEADERS",
    "SSE_MEDIA_TYPE",
    "router",
]
