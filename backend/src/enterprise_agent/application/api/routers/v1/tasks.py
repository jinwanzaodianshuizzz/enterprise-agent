"""Task 创建与取消端点（Phase 2.0e · EA-2E0-T04 · 规格 §7；
Phase 2.0c · 切片 C · EA-2C0-T06 · 规格 §12）。

**两个端点** —— ``POST /sessions/{session_id}/tasks``（创建）与
``POST /sessions/{session_id}/tasks/{task_id}/cancel``（取消）：

* 校验请求体与 ``Idempotency-Key`` 请求头；
* 鉴权（身份由服务端从 Bearer 令牌解析）；
* 编排调用（``TaskService``）；
* 转响应。

**请求体不含任何身份字段** —— 与既有端点同一纪律
（``CLAUDE.md`` §4 红线 6）：租户与创建者由**服务端解析的身份**注入。

**返回 202** —— 请求体已被**接受并持久化**，但**尚未执行**；
执行在 Worker 侧（``POST /sessions/{id}/messages`` 那条**同步**路径不动）。

**路由只做四件事**（``CLAUDE.md`` §6.1）：请求体校验 → 取依赖 → 调服务 →
转响应。**无业务编排** —— 事务边界在服务层（规格 §6.3）。
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from enterprise_agent.application.api.deps import (
    get_bearer_token,
    get_request_id,
    get_settings,
    get_task_cancel_service,
    get_task_service,
)
from enterprise_agent.application.api.exceptions import ValidationError
from enterprise_agent.application.api.idempotency import parse_idempotency_key
from enterprise_agent.application.services.task_cancel_service import TaskCancelService
from enterprise_agent.application.services.task_service import TaskService
from enterprise_agent.infrastructure.config.settings import Settings

router = APIRouter(tags=["v1"])

#: ``Idempotency-Key`` 请求头的**名字**。
#:
#: **固定常量而非配置项** —— 它是消息契约的一部分（ADR-0038 D2）。
IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"


class CreateTaskRequest(BaseModel):
    """Task 创建请求体。

    **与** ``POST /agent/execute`` **同构**（规格 §7.3）——
    同一批用户、同一套语义口径。

    **多余字段一律忽略**（``extra="ignore"``）—— 携带身份字段
    **不报错、也不生效**。

    **``query`` 有默认值** —— 缺失时**不**交由 pydantic 产 422，
    而是落到语义校验产 **400**（规格 §7.6：「``query`` 缺失、为空、
    纯空白」一律 400 ``VALIDATION_ERROR``）。
    """

    model_config = ConfigDict(extra="ignore")

    #: 用户输入。**必填**（缺失或空白由业务校验拒绝 → 400）。
    query: str = ""
    #: 附加元数据 —— 可空；原样进 ``input_payload``。
    metadata: dict[str, Any] | None = None


@router.post(
    "/sessions/{session_id}/tasks",
    summary="创建任务",
    status_code=202,
    response_description="已受理的任务标识",
)
async def create_task(
    session_id: uuid.UUID,
    body: CreateTaskRequest,
    request: Request,
    request_id: str = Depends(get_request_id),
    settings: Settings = Depends(get_settings),  # noqa: B008
    # **B008 豁免**：``Depends(...)`` 是 FastAPI 的标准依赖注入写法。
    bearer_token: str | None = Depends(get_bearer_token),
    service: TaskService = Depends(get_task_service),  # noqa: B008
) -> dict[str, Any]:
    """创建任务：落 user 消息 + 建 Task + 登记 Outbox 事件。

    **成功（202）**：``{request_id, task_id, session_id, status}``。

    **失败**：统一错误信封 ——

    * ``400`` ``VALIDATION_ERROR`` —— ``query`` 缺失 / 为空 / 超长，
      或 ``Idempotency-Key`` 非法；
    * ``400`` ``TASK_IDEMPOTENCY_CONFLICT`` —— 幂等键命中另一个会话；
    * ``404`` ``RESOURCE_NOT_FOUND`` —— 会话对当前身份不可见；
    * ``503`` ``DEPENDENCY_UNAVAILABLE`` —— 本租户无已发布的配置快照。
    """
    _validate_query(body.query, settings.agent_max_query_length)
    idempotency_key = parse_idempotency_key(request.headers.get(IDEMPOTENCY_KEY_HEADER))

    result = await service.create_task(
        bearer_token=bearer_token,
        session_id=session_id,
        query=body.query,
        metadata=body.metadata,
        idempotency_key=idempotency_key,
    )

    return {
        "request_id": request_id,
        "task_id": str(result.task_id),
        "session_id": str(result.session_id),
        "status": result.status,
    }


@router.post(
    "/sessions/{session_id}/tasks/{task_id}/cancel",
    summary="取消任务",
    status_code=202,
    response_description="已受理的取消请求",
)
async def cancel_task(
    session_id: uuid.UUID,
    task_id: uuid.UUID,
    request: Request,
    request_id: str = Depends(get_request_id),
    # **B008 豁免**：``Depends(...)`` 是 FastAPI 的标准依赖注入写法。
    bearer_token: str | None = Depends(get_bearer_token),
    service: TaskCancelService = Depends(get_task_cancel_service),  # noqa: B008
) -> dict[str, Any]:
    """请求取消一个正在执行（或排队）的任务。

    **成功（202）**：``{request_id, task_id, session_id, status}``。

    **202 而非 200** —— 取消是**请求**，实际生效由 Worker 异步完成
    （ADR-0042 D10）。

    **幂等** —— 已取消再取消返回 **202 + 当前状态**，**不报错**。

    **失败**：统一错误信封 —— ``404`` ``RESOURCE_NOT_FOUND``
    （会话或 Task 对当前身份不可见）。
    """
    result = await service.cancel_task(
        bearer_token=bearer_token,
        session_id=session_id,
        task_id=task_id,
    )

    return {
        "request_id": request_id,
        "task_id": str(result.task_id),
        "session_id": str(result.session_id),
        "status": result.status,
    }


def _validate_query(query: str, limit: int) -> None:
    """按**配置项**校验查询文本 —— 超限或为空 ⇒ **400**。

    **为什么不是 422** —— 422 保留给**请求参数结构**校验失败
    （pydantic 层面）；语义校验失败走 400
    （见 ``docs/api/http-error-envelope.md`` 的映射表）。

    **为什么不在 pydantic 层做长度校验** —— 上限来自
    ``EA_AGENT_MAX_QUERY_LENGTH``，随部署形态变化；
    协议层的静态上限会让「把上限调大」不生效。

    :param query: 用户输入。
    :param limit: 长度上限。
    :raises ValidationError: 为空、纯空白或超长。
    """
    if not query or not query.strip():
        raise ValidationError(
            "query 不能为空",
            details={"reason": "query_required"},
        )
    if len(query) > limit:
        raise ValidationError(
            f"query 长度不得超过 {limit}",
            details={"reason": "query_too_long", "limit": limit},
        )


__all__ = [
    "IDEMPOTENCY_KEY_HEADER",
    "CreateTaskRequest",
    "router",
]
