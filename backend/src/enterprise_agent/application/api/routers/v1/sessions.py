"""会话与消息端点（Phase 1.2 · EA-1120-T06）。

四个端点：

* ``POST /sessions`` —— 建立会话（登录后建立会话并落库）；
* ``GET  /sessions`` —— 列出会话（会话列表）；
* ``GET  /sessions/{session_id}/messages`` —— 取消息历史；
* ``POST /sessions/{session_id}/messages`` —— 发消息（落库 + 同步执行）。

**请求体不含任何身份字段** —— 与 ``POST /agent/execute`` 同一纪律
（``CLAUDE.md`` §4 红线 6）：租户与创建者由**服务端解析的身份**注入，
客户端连表达身份的字段都没有。

**路由只做三件事**（``CLAUDE.md`` §6.1）：请求体校验 → 取依赖 → 调服务 →
转响应。**无会话业务逻辑**。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict

from enterprise_agent.application.api.deps import (
    get_bearer_token,
    get_request_id,
    get_session_service,
    get_settings,
)
from enterprise_agent.application.services.session_service import SessionService
from enterprise_agent.infrastructure.config.settings import Settings

router = APIRouter(tags=["v1"])

#: 会话列表的**默认**返回条数。
#:
#: 固定常量而非配置项 —— 它是「一屏能看多少」的默认值，不是部署形态。
DEFAULT_SESSION_LIMIT = 50

#: 会话列表的**最大**返回条数。
#:
#: **必须有上界** —— 无上限的列表端点会被一张大表拖垮。
MAX_SESSION_LIMIT = 200


class SendMessageRequest(BaseModel):
    """发消息请求体。

    **多余字段一律忽略**（``extra="ignore"``）—— 与 ``POST /agent/execute``
    同一纪律（携带身份字段**不报错、也不生效**）。
    """

    model_config = ConfigDict(extra="ignore")

    #: 用户输入。**必填**；空白串由业务校验拒绝（400）。
    content: str


@router.post(
    "/sessions",
    summary="建立会话",
    status_code=201,
    response_description="新建会话的标识",
)
async def create_session(
    # **B008 豁免**：``Depends(...)`` 是 FastAPI 的标准依赖注入写法 ——
    # 它在**函数定义时**声明依赖，正是该框架的既定契约。
    # **B008 豁免**：``Depends(...)`` 是 FastAPI 的标准依赖注入写法。
    bearer_token: str | None = Depends(get_bearer_token),
    service: SessionService = Depends(get_session_service),  # noqa: B008
) -> dict[str, Any]:
    """建立会话并落库。

    **成功（201）**：``{session_id, thread_id, created_at}``。

    **失败**：统一错误信封 —— 状态码映射见规格 §4.5。
    """
    result = await service.create_session(bearer_token=bearer_token)

    return {
        "session_id": str(result.session_id),
        "thread_id": str(result.thread_id),
        "created_at": result.created_at.isoformat(),
    }


@router.get(
    "/sessions",
    summary="列出会话",
    response_description="会话列表与总数",
)
async def list_sessions(
    limit: int = Query(
        default=DEFAULT_SESSION_LIMIT,
        ge=1,
        le=MAX_SESSION_LIMIT,
        description=f"返回条数上限（1 ~ {MAX_SESSION_LIMIT}）",
    ),
    offset: int = Query(default=0, ge=0, description="跳过的条数"),
    # **B008 豁免**：``Depends(...)`` 是 FastAPI 的标准依赖注入写法。
    bearer_token: str | None = Depends(get_bearer_token),
    service: SessionService = Depends(get_session_service),  # noqa: B008
) -> dict[str, Any]:
    """列出当前身份可见的会话（按最近活跃倒序）。

    **成功（200）**：
    ``{items: [{session_id, thread_id, title, created_at, updated_at}], total}``。

    **失败**：统一错误信封。
    """
    sessions, total = await service.list_sessions(
        bearer_token=bearer_token,
        limit=limit,
        offset=offset,
    )

    return {
        "items": [
            {
                "session_id": str(item.session_id),
                "thread_id": str(item.thread_id),
                "title": item.title,
                "created_at": item.created_at.isoformat(),
                "updated_at": item.updated_at.isoformat(),
            }
            for item in sessions
        ],
        "total": total,
    }


@router.get(
    "/sessions/{session_id}/messages",
    summary="取消息历史",
    response_description="会话的消息历史",
)
async def list_messages(
    session_id: uuid.UUID,
    # **B008 豁免**：``Depends(...)`` 是 FastAPI 的标准依赖注入写法。
    bearer_token: str | None = Depends(get_bearer_token),
    service: SessionService = Depends(get_session_service),  # noqa: B008
) -> dict[str, Any]:
    """取会话的消息历史（按 ``seq`` 升序）。

    **成功（200）**：
    ``{items: [{message_id, role, content, seq, created_at}], total}``。

    **失败**：会话不存在或不属于当前身份 ⇒ **404**。
    """
    messages = await service.list_messages(
        bearer_token=bearer_token,
        session_id=session_id,
    )

    return {
        "items": [
            {
                "message_id": str(item.message_id),
                "role": item.role,
                "content": item.content,
                "seq": item.seq,
                "created_at": item.created_at.isoformat(),
            }
            for item in messages
        ],
        "total": len(messages),
    }


@router.post(
    "/sessions/{session_id}/messages",
    summary="发送消息",
    response_description="Agent 答复",
)
async def send_message(
    session_id: uuid.UUID,
    body: SendMessageRequest,
    request_id: str = Depends(get_request_id),
    settings: Settings = Depends(get_settings),  # noqa: B008
    # **B008 豁免**：``Depends(...)`` 是 FastAPI 的标准依赖注入写法。
    bearer_token: str | None = Depends(get_bearer_token),
    service: SessionService = Depends(get_session_service),  # noqa: B008
) -> dict[str, Any]:
    """发一条消息：落 user 消息 → 同步执行 Agent → 落 assistant 消息。

    **成功（200）**：
    ``{request_id, session_id, message_id, answer, model, usage?}``。

    **失败**：统一错误信封 —— 状态码映射见规格 §4.5。
    """
    _validate_content_length(body.content, settings.agent_max_query_length)

    result = await service.send_message(
        bearer_token=bearer_token,
        session_id=session_id,
        content=body.content,
        request_id=request_id,
    )

    response: dict[str, Any] = {
        "request_id": result.request_id,
        "session_id": str(result.session_id),
        "message_id": str(result.message_id),
        "answer": result.answer,
        "model": result.model,
    }
    # ``usage`` 为 ``None`` 时**省略**（与 ``POST /agent/execute`` 同一口径）——
    # 返回 ``null`` 占位会让前端误以为「用量是 0」。
    if result.usage is not None:
        response["usage"] = result.usage
    return response


def _validate_content_length(content: str, limit: int) -> None:
    """按**配置项**校验消息长度 —— 超限 ⇒ **422**。

    **为什么不在 pydantic 层做**：上限来自 ``EA_AGENT_MAX_QUERY_LENGTH``，
    随部署形态变化；协议层的静态上限会让「把上限调大」不生效。
    这里抛 :class:`RequestValidationError` —— 接入层的既有处理器会把它
    转成 **422** 错误信封，**不新增 HTTP 层异常类型**。

    与 ``POST /agent/execute`` 的同一手法。

    :param content: 消息内容。
    :param limit: 长度上限。
    :raises RequestValidationError: 超出上限。
    """
    if len(content) > limit:
        raise RequestValidationError(
            [
                {
                    "type": "string_too_long",
                    "loc": ("body", "content"),
                    "msg": f"content 长度不得超过 {limit}",
                    "input": content,
                }
            ]
        )


__all__ = [
    "DEFAULT_SESSION_LIMIT",
    "MAX_SESSION_LIMIT",
    "SendMessageRequest",
    "router",
]
