"""Agent 运行时的**装配入口**（Application 层 · 两个进程共用）。

（Phase 2.0b · 切片 B · EA-2B0-T07）

**为什么单独成模块** —— Agent 执行引擎的**构图与编译**只有**一份实现**，
但它被**两个进程**需要：

* **API 进程** —— 同步执行一次 Agent 交互（``POST /agent/execute``）；
* **Agent Worker 进程** —— 消费队列消息后执行 Task（切片 B）。

放在 ``application/api/app.py`` 里的话，Worker 就得 import 整个 API 应用
模块（FastAPI、路由、异常处理……）—— **组合层之间的横向依赖**，
Worker 会随 API 层的演进而动。

**两个装配入口**：

* :func:`assemble_agent_engine` —— 只要**引擎 + 模型实现**（Worker 用）；
* :func:`assemble_agent_runtime` —— 引擎 + **身份提供方 + 登录服务**
  （API 用；Worker **不需要**身份 —— 身份一律由 Task 行反查）。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from enterprise_agent.application.iam.auth_service import AuthService
from enterprise_agent.application.iam.identity import (
    IdentityProvider,
    StaticDevelopmentIdentity,
)
from enterprise_agent.application.iam.token_identity import (
    CompositeIdentityProvider,
    TokenIdentityProvider,
)
from enterprise_agent.application.iam.tokens import TokenIssuer
from enterprise_agent.harness.engine.agent_engine import AgentEngine
from enterprise_agent.harness.engine.limits import ExecutionLimits
from enterprise_agent.harness.graph.builder import MIN_RECURSION_LIMIT, build_state_graph
from enterprise_agent.harness.graph.executor import LangGraphExecutor
from enterprise_agent.harness.prompts import DEFAULT_SYSTEM_PROMPT
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.database.checkpointer import CheckpointerHandle
from enterprise_agent.integration.llm.openai_compatible import OpenAICompatibleChatModel
from enterprise_agent.runtime.ports.event_port import EventPort

__all__ = [
    "AgentRuntime",
    "assemble_agent_engine",
    "assemble_agent_runtime",
    "build_chat_model",
]


@dataclass(frozen=True)
class AgentRuntime:
    """装配好的 Agent 运行时组件。

    :param engine: Agent 执行引擎。
    :param identity_provider: 身份提供方；**既未配置开发态身份、也未启用
        令牌身份时为 ``None``**（接入层据此返回 503「身份提供方未装配」）。
    :param auth_service: 登录服务；**令牌身份未启用时为 ``None``**
        （接入层据此返回 503「登录服务未装配」）。
    :param chat_model: 模型实现 —— 关闭期需要释放它的 HTTP 客户端。
    """

    engine: AgentEngine
    identity_provider: IdentityProvider | None
    auth_service: AuthService | None
    chat_model: OpenAICompatibleChatModel


def build_chat_model(settings: Settings) -> OpenAICompatibleChatModel:
    """从进程配置构造模型实现。

    **模型接入参数未配置时构造照常成功**（规格 §五已确认裁决 #1）——
    「模型不可用」是**部署形态**，不是代码缺陷；进程照常启动，
    端点在执行期返回 503。

    :param settings: 进程配置。
    :return: 模型实现。
    """
    return OpenAICompatibleChatModel(
        base_url=settings.model_base_url,
        model=settings.model_name,
        api_key=settings.model_api_key,
    )


async def assemble_agent_engine(
    settings: Settings,
    *,
    checkpointer: CheckpointerHandle | None = None,
    event_port: EventPort | None = None,
) -> tuple[AgentEngine, OpenAICompatibleChatModel]:
    """**启动期**构图、编译并装配 Agent **执行引擎**。

    **顺序**（规格 §7.3）：构造模型实现 → 构图 → 编译 → 装配。

    **为什么 eager compile（启动期）而不是 lazy（首次请求）**：

    1. 构图写错（节点名重复、边指向不存在的节点）属于**代码缺陷**，
       应当在启动时暴露，而不是让第一个用户请求吃一发 500；
    2. 启动期失败时进程阶段走 ``FAILED`` 终态，就绪探针不通过，
       编排系统不会把流量打进来 —— 与 Phase 0.7 的阶段状态机天然契合；
    3. 编译一次、复用多次，符合编译产物的预期用法。

    **模型接入参数未配置不构成启动失败** —— 构图与编译**不依赖模型连通性**。

    **迭代上限不足在启动期暴露** —— ``EA_AGENT_MAX_ITERATIONS`` 配得过小
    （低于 :data:`MIN_RECURSION_LIMIT`）时，**每个请求**都会立刻触发迭代
    超限。这样的配置错误**必须启动即失败**，而不是让进程带着一个
    「所有请求都 400」的运行时炸点跑起来。

    :param settings: 进程配置。
    :param checkpointer: Checkpointer 句柄；``None`` 表示**不落持久状态**
        —— **API 进程走的是这条路**（API 不跑图，装 Checkpointer 只是
        白占连接；ADR-0042 D11）。**Worker 进程必须传**。
    :param event_port: 事件发布出口 —— **透传给图节点**，由 ``generate``
        节点发出 ``LLM_STARTED`` / ``LLM_COMPLETED``
        （Phase 2.0c · 切片 C · ADR-0042 D4）。**Worker 进程必须传** ——
        不传则生产链路上**永远不会**产生模型调用事件。
    :return: ``(引擎, 模型实现)``。
    :raises Exception: 构图 / 编译失败**原样抛出** —— 由 lifespan 转成启动失败。
    :raises ValueError: 迭代上限低于本图所需的最小值。
    """
    if settings.agent_max_iterations < MIN_RECURSION_LIMIT:
        raise ValueError(
            f"EA_AGENT_MAX_ITERATIONS={settings.agent_max_iterations} 过小："
            f"本图至少需要 {MIN_RECURSION_LIMIT}（节点数 + 1）"
        )

    chat_model = build_chat_model(settings)

    graph = build_state_graph(
        chat_model=chat_model,
        system_prompt=DEFAULT_SYSTEM_PROMPT,
        model_name=settings.model_name,
        timeout_seconds=settings.model_timeout_seconds,
        # **事件出口** —— 图节点据此发出模型调用事件。
        event_port=event_port,
    )
    executor = LangGraphExecutor(
        graph=graph,
        max_iterations=settings.agent_max_iterations,
        # **Checkpointer 只在 Worker 侧装配** —— API 进程传 ``None``，
        # 图不落任何持久状态。
        checkpointer=None if checkpointer is None else checkpointer.saver,
    )
    # **编译在启动期** —— 失败即启动失败。
    await executor.compile()

    engine = AgentEngine(
        graph_runner=executor,
        chat_model=chat_model,
        prompt=DEFAULT_SYSTEM_PROMPT,
        limits=ExecutionLimits(
            max_iterations=settings.agent_max_iterations,
            execution_timeout_seconds=settings.agent_execution_timeout_seconds,
        ),
    )

    return engine, chat_model


async def assemble_agent_runtime(
    settings: Settings,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    checkpointer: CheckpointerHandle | None = None,
    event_port: EventPort | None = None,
) -> AgentRuntime:
    """装配 Agent 运行时（**引擎 + 身份 + 登录服务**）—— API 进程用。

    **身份提供方的装配口径**见下方注释；Worker 只需要引擎，用
    :func:`assemble_agent_engine` 即可（不碰身份那一套）。

    :param settings: 进程配置。
    :param session_factory: 数据库会话工厂；``None`` 表示数据库未启用
        —— 此时**令牌身份无法装配**（校验令牌要回查用户）。
    :param checkpointer: Checkpointer 句柄；``None`` 表示**不装配**
        —— **API 进程走的是这条路**；Worker 进程必须传（ADR-0042 D11）。
    :param event_port: 事件发布出口；``None`` 表示**不发模型调用事件**
        —— **API 进程走的是这条路**（同步路径的事件属另一条链路）；
        Worker 进程必须传（ADR-0042 D4）。
    :return: 装配好的组件。
    :raises Exception: 构图 / 编译失败**原样抛出** —— 由 lifespan 转成启动失败。
    :raises ValueError: 迭代上限低于本图所需的最小值。
    """
    engine, chat_model = await assemble_agent_engine(
        settings, checkpointer=checkpointer, event_port=event_port
    )

    # —— 身份提供方（Phase 1.1 · ADR-0037 D6）——
    #
    # **两条路**：
    # * **Bearer 令牌**（优先）—— 需要 ``EA_AUTH_TOKEN_SECRET`` 与数据库；
    # * **开发态静态身份**（回退）—— 需要 ``EA_DEV_IDENTITY_*``。
    #
    # **生产环境只有令牌一条路** —— 开发态身份在生产**不装配**
    # （``Settings`` 的启动期护栏），所以「回退」在生产**自动不存在**，
    # 不需要额外的环境判断分支。
    development_provider: IdentityProvider | None = None
    if settings.dev_identity_tenant_id.strip() and settings.dev_identity_user_id.strip():
        development_provider = StaticDevelopmentIdentity(settings)

    token_provider: IdentityProvider | None = None
    auth_service: AuthService | None = None
    secret = settings.auth_token_secret
    secret_text = secret.get_secret_value() if secret is not None else ""
    if secret_text.strip() and session_factory is not None:
        tokens = TokenIssuer(
            secret=secret_text,
            issuer=settings.auth_token_issuer,
            ttl_seconds=settings.auth_token_ttl_seconds,
        )
        token_provider = TokenIdentityProvider(
            tokens=tokens, session_factory=session_factory
        )
        auth_service = AuthService(tokens=tokens)

    # **两者都没有时装配出来的是一个「必然失败」的对象**，不如**不装配**：
    # 接入层据此返回 503「身份提供方未装配」，与「身份已装配但未配置」
    # 的理由可区分（规格 §13.6）。
    identity_provider: IdentityProvider | None = None
    if token_provider is not None or development_provider is not None:
        identity_provider = CompositeIdentityProvider(
            token_provider=token_provider,
            development_provider=development_provider,
        )

    return AgentRuntime(
        engine=engine,
        identity_provider=identity_provider,
        auth_service=auth_service,
        chat_model=chat_model,
    )
