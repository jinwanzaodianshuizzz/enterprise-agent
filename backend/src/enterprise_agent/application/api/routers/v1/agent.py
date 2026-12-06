"""Agent 执行端点。

（Phase 1.0 · EA-1000-T13 · 规格 §11）

``POST {EA_API_PREFIX}/agent/execute`` —— **同步**跑一次完整 Agent 执行。

**路由只做三件事**（``CLAUDE.md`` §6.1）：请求体校验 → 取依赖 → 调服务 →
转响应。**无 Agent 业务逻辑**。

**请求体里没有任何身份字段** —— 客户端**连表达身份的字段都没有**，从根上
杜绝伪造（规格 §11.2）。多余字段一律**忽略**（规格 §五已确认裁决 #4），
携带 ``tenant_id`` / ``user_id`` / ``roles`` **不报错、也不生效**。

**422 与 400 的判定口径分开**（规格 §11.3）：

* **长度超限 → 422**（请求参数校验失败）；
* **去空白后为空 → 400**（业务校验，由 Engine 抛校验异常）。

⚠️ **不得**在 pydantic 层把 ``query`` 先 strip 再判空 —— 那会让空白串落成
422，与规格要求的 400 冲突。

**依赖不可用优先于入参校验**（规格 §11.3 的补充口径）：

FastAPI **先解析依赖、再校验请求体** —— 身份提供方未装配时，依赖注入
先抛 503，请求体的 422 / 空白串的 400 **根本走不到**。

**这是有意为之**：服务在「身份提供方未装配」时**整体不可用**，
此时报 503（服务不可用）比报 422（你的参数错了）更贴近真实 ——
调用方改参数并不能让服务变得可用。规格 §11.3 的状态码表按**情形**
列举，本条补充说明**情形的优先级**。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, field_validator

from enterprise_agent.application.api.deps import (
    get_agent_engine,
    get_bearer_token,
    get_identity_provider,
    get_request_id,
    get_settings,
)
from enterprise_agent.application.iam.identity import IdentityProvider
from enterprise_agent.application.services.agent_service import AgentService
from enterprise_agent.harness.engine.agent_engine import AgentEngine
from enterprise_agent.infrastructure.config.settings import Settings

router = APIRouter(tags=["v1"])

#: ``metadata`` 的上限（规格 §五已确认裁决 #3）—— **固定常量**，
#: 不新增配置项。
#:
#: 之所以固定：``metadata`` 是调用方自带的**轻量**上下文，
#: 上限的意图是「别拿它当数据通道」，而不是「精确控制体量」。
METADATA_MAX_ENTRIES = 32
METADATA_MAX_KEY_LENGTH = 64
METADATA_MAX_VALUE_LENGTH = 512


class AgentExecuteRequest(BaseModel):
    """Agent 执行请求体。

    **多余字段一律忽略**（``extra="ignore"``）—— 携带身份字段
    **不报错、也不生效**（规格 §五已确认裁决 #4）。

    **``query`` 不在协议层设长度上限**：上限来自配置项
    ``EA_AGENT_MAX_QUERY_LENGTH``，**随部署形态变化** —— 协议层的
    静态上限会让「把上限调大」这件事不生效。长度校验因此放在路由里
    （见 :func:`_校验查询长度`），失败仍产出 **422** 错误信封。
    """

    model_config = ConfigDict(extra="ignore")

    #: 用户输入。**必填**；空白串由业务校验拒绝（400）。
    query: str
    #: 调用方自带的轻量上下文。**只透传**，不参与权限判定。
    metadata: dict[str, str] | None = None

    @field_validator("metadata")
    @classmethod
    def _validate_metadata_limits(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        """校验 ``metadata`` 的条目数 / 键长 / 值长上限。

        超限 → **422**（请求参数校验失败）。
        """
        if value is None:
            return None
        if len(value) > METADATA_MAX_ENTRIES:
            raise ValueError(f"metadata 条目数不得超过 {METADATA_MAX_ENTRIES}")
        for key, item in value.items():
            if len(key) > METADATA_MAX_KEY_LENGTH:
                raise ValueError(f"metadata 的键长度不得超过 {METADATA_MAX_KEY_LENGTH}")
            if len(item) > METADATA_MAX_VALUE_LENGTH:
                raise ValueError(f"metadata 的值长度不得超过 {METADATA_MAX_VALUE_LENGTH}")
        return value


def _validate_query_length(query: str, limit: int) -> None:
    """按**配置项**校验查询长度 —— 超限 → **422**。

    **为什么不在 pydantic 层做**：上限来自 ``EA_AGENT_MAX_QUERY_LENGTH``，
    随部署形态变化；协议层的静态上限会让「把上限调大」不生效。
    这里抛 :class:`RequestValidationError` —— 接入层的既有处理器会把它
    转成 **422** 错误信封，**不新增 HTTP 层异常类型**。

    :param query: 用户输入。
    :param 上限: 长度上限。
    :raises RequestValidationError: 超出上限。
    """
    if len(query) > limit:
        raise RequestValidationError(
            [
                {
                    "type": "string_too_long",
                    "loc": ("body", "query"),
                    "msg": f"query 长度不得超过 {limit}",
                    "input": query,
                }
            ]
        )


@router.post(
    "/agent/execute",
    summary="执行一次 Agent 交互",
    response_description="Agent 答复与用量",
)
async def execute_agent(
    body: AgentExecuteRequest,
    # **B008 豁免**：``Depends(...)`` 是 FastAPI 的标准依赖注入写法 ——
    # 它在**函数定义时**声明依赖，正是该框架的既定契约。
    request_id: str = Depends(get_request_id),
    engine: AgentEngine = Depends(get_agent_engine),  # noqa: B008
    identity_provider: IdentityProvider = Depends(get_identity_provider),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
    bearer_token: str | None = Depends(get_bearer_token),
) -> dict[str, Any]:
    """执行一次 Agent 交互并返回答复。

    **成功（200）**：``{request_id, answer, model, usage?}`` ——
    ``usage`` 为 ``None`` 时**省略该字段**。

    **失败**：统一错误信封 —— 状态码映射见规格 §11.3。
    """
    _validate_query_length(body.query, settings.agent_max_query_length)

    service = AgentService(engine=engine, identity_provider=identity_provider)
    return await service.execute(
        query=body.query,
        request_id=request_id,
        metadata=body.metadata,
        bearer_token=bearer_token,
    )


__all__ = [
    "METADATA_MAX_ENTRIES",
    "METADATA_MAX_KEY_LENGTH",
    "METADATA_MAX_VALUE_LENGTH",
    "AgentExecuteRequest",
    "router",
]
