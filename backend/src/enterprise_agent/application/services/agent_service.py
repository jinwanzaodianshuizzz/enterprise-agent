"""Agent 服务层 —— 应用层编排。

（Phase 1.0 · EA-1000-T11 · 规格 §11.4）

**编排四步**：

1. 向身份提供方取可信身份；
2. 组装 ``ExecutionContext``；
3. 调 ``AgentEngine.execute(...)``；
4. 把执行结果转成响应字典。

**路由里不出现任何 Agent 业务逻辑**（``CLAUDE.md`` §6.1）—— 路由只做
「校验 → 取依赖 → 调服务 → 转响应」。

**服务层不捕获业务异常**（规格 §12.2）—— 统一由接入层的错误边界收敛为
错误信封。**唯一例外**是模型接入参数未配置：那一条要翻译成 **503**
（``DependencyUnavailableError``），而 **HTTP 语义的翻译权在 Application 层**
—— Integration 层不认 HTTP（规格 §五已确认裁决 #1）。

**服务层不做权限判定**（``CLAUDE.md`` §4 红线 7）—— 权限校验属 Tool
Executor（Phase 4）。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from enterprise_agent.application.api.exceptions import DependencyUnavailableError
from enterprise_agent.application.iam.identity import (
    AuthenticatedIdentity,
    IdentityProvider,
)
from enterprise_agent.harness.engine.agent_engine import AgentEngine, AgentExecutionResult
from enterprise_agent.harness.engine.errors import AgentValidationError
from enterprise_agent.integration.llm.errors import LLMNotConfiguredError
from enterprise_agent.shared.execution_context import ExecutionContext

logger = logging.getLogger(__name__)


class AgentService:
    """应用层编排：身份 → 上下文 → Engine → 响应。"""

    def __init__(self, *, engine: AgentEngine, identity_provider: IdentityProvider) -> None:
        """构造服务。

        :param engine: Agent 执行引擎。
        :param identity_provider: 可信身份提供方。
        """
        self._engine = engine
        self._identity_provider = identity_provider

    async def execute(
        self,
        *,
        query: str,
        request_id: str,
        metadata: Mapping[str, Any] | None = None,
        bearer_token: str | None = None,
        identity: AuthenticatedIdentity | None = None,
    ) -> dict[str, Any]:
        """执行一次 Agent 交互并返回响应字典。

        :param query: 用户输入。
        :param request_id: 请求追踪 ID —— 与日志、错误信封同源。
        :param metadata: 调用方自带的轻量上下文；**只透传**。
        :param bearer_token: 请求携带的 Bearer 令牌 —— 透传给身份提供方
            （Phase 1.1 · ADR-0037 D6）。
        :param identity: **已解析**的可信身份 —— 调用方已经解析过时传入，
            避免**重复解析**（令牌身份每次解析都要回查数据库）。
            ``None`` 时由本服务从 ``bearer_token`` 解析。
        :return: 响应字典 —— ``usage`` 为 ``None`` 时**省略该字段**
            （不返回 ``null`` 占位）。
        :raises AgentValidationError: ``query`` 为空白串（**400**）。
        :raises DependencyUnavailableError: 模型接入参数未配置（**503**）。
        :raises Exception: 其余业务异常**原样上抛**。
        """
        # **空白 query 的判定放在服务层**（规格 §11.3）——
        # Engine 里也有一份，但那是**纵深防御**：接入层面对的是「执行入口」，
        # 契约不应依赖被调用方的内部实现。
        #
        # ⚠️ **不得**在 pydantic 层把 ``query`` 先 strip 再判空 ——
        # 那会让空白串落成 422，与规格要求的 400 冲突。
        if not isinstance(query, str) or not query.strip():
            raise AgentValidationError("query 不能为空")

        # **已解析的身份直接复用** —— 调用方（会话服务）解析过一次，
        # 再解析一次会**重复回查数据库**（令牌身份每次解析都查用户与角色）。
        if identity is None:
            identity = await self._identity_provider.current_identity(bearer_token)

        context = ExecutionContext(
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            roles=identity.roles,
            permissions=identity.permissions,
            request_id=request_id,
            conversation_metadata=dict(metadata) if metadata else {},
            # **三个 ID 恒为 None**（规格 §9.2）—— 本阶段无持久化来源，
            # Phase 2 由 Runtime 侧填充，调用方签名不变。
            session_id=None,
            task_id=None,
            run_id=None,
        )

        try:
            result = await self._engine.execute(context, query)
        except LLMNotConfiguredError as exc:
            # **唯一被捕获的异常** —— 且**只捕获这一个类型**，
            # 不扩大到整个 ``LLMError`` 家族（否则真实的上游失败会被
            # 误报成「依赖未配置」）。
            logger.warning("模型接入参数未配置 request_id=%s", request_id)
            raise DependencyUnavailableError(
                "模型接入参数未配置，相关能力当前不可用",
                details={"reason": "model_not_configured"},
            ) from exc

        return self._to_response(result, request_id=request_id)

    @staticmethod
    def _to_response(result: AgentExecutionResult, *, request_id: str) -> dict[str, Any]:
        """把执行结果转成响应字典。

        ``usage`` 为 ``None`` 时**省略该字段** —— 返回 ``null`` 占位会让
        前端误以为「用量是 0」。
        """
        response: dict[str, Any] = {
            "request_id": request_id,
            "answer": result.answer,
            "model": result.model,
        }
        if result.usage is not None:
            response["usage"] = {
                "input_tokens": result.usage.input_tokens,
                "output_tokens": result.usage.output_tokens,
                "total_tokens": result.usage.total_tokens,
            }
        return response


__all__ = ["AgentService"]
