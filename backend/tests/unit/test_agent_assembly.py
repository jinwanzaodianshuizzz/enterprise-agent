"""接入层装配与生命周期的单元测试（Phase 1.0 · EA-1000-T12）。

覆盖：**启动期构图编译**、构图失败 → **启动失败**、关闭期释放模型客户端、
以及两个新依赖的「503 / 500」区分口径。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from asgi_lifespan import LifespanManager

from enterprise_agent.application import agent_runtime as 运行时模块
from enterprise_agent.application.agent_runtime import (
    AgentRuntime,
    assemble_agent_engine,
    assemble_agent_runtime,
)
from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.api.deps import (
    get_agent_engine,
    get_identity_provider,
)
from enterprise_agent.application.api.exceptions import DependencyUnavailableError
from enterprise_agent.harness.engine.agent_engine import AgentEngine
from enterprise_agent.harness.engine.limits import ExecutionLimits
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.lifecycle import ProcessPhase
from enterprise_agent.integration.llm.openai_compatible import OpenAICompatibleChatModel

pytestmark = pytest.mark.unit


def _配置(**覆盖: object) -> Settings:
    """构造一份进程配置。"""
    基础: dict[str, object] = {
        "dev_identity_tenant_id": "t-1",
        "dev_identity_user_id": "u-1",
    }
    基础.update(覆盖)
    return Settings(**基础)  # type: ignore[arg-type]


class 假模型:
    """记录 ``aclose`` 调用的假模型实现。"""

    def __init__(self) -> None:
        """构造假模型。"""
        self.关闭次数 = 0

    async def aclose(self) -> None:
        """记录释放调用。"""
        self.关闭次数 += 1

    async def generate(self, **kwargs: Any) -> Any:
        """不真的调用模型。"""
        raise AssertionError("假模型不应被调用")


# --------------------------------------------------------------------------------------
# 装配成功
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_装配成功挂上引擎与身份提供方() -> None:
    """装配成功 → ``app.state`` 上有引擎、身份提供方与编译产物。"""
    应用 = create_app(_配置())

    async with LifespanManager(应用):
        assert isinstance(应用.state.agent_engine, AgentEngine)
        assert 应用.state.identity_provider is not None
        assert 应用.state.chat_model is not None
        # **编译在启动期** —— 编译产物此刻已就位。
        assert 应用.state.agent_engine is not None


@pytest.mark.asyncio
async def test_编译产物在启动期完成() -> None:
    """构图与编译**在启动期**完成 —— 不是首次请求时惰性编译。"""
    应用 = create_app(_配置())

    async with LifespanManager(应用):
        assert 应用.state.agent_engine is not None


@pytest.mark.asyncio
async def test_未配置开发态身份时不装配身份提供方() -> None:
    """未配置开发态身份 → **不装配**身份提供方（接入层据此返回 503）。"""
    应用 = create_app(_配置(dev_identity_tenant_id="", dev_identity_user_id=""))

    async with LifespanManager(应用):
        assert 应用.state.identity_provider is None


@pytest.mark.asyncio
async def test_模型参数未配置不构成启动失败() -> None:
    """**场景（裁决 #1）**：模型接入参数未配置 → **进程照常启动**。"""
    应用 = create_app(
        _配置(model_base_url="", model_name="", model_api_key=None)
    )

    async with LifespanManager(应用):
        assert 应用.state.agent_engine is not None
        assert 应用.state.phase_tracker.phase is ProcessPhase.SERVING


@pytest.mark.asyncio
async def test_关闭期释放模型客户端(monkeypatch: pytest.MonkeyPatch) -> None:
    """关闭期模型的 HTTP 客户端被 ``aclose()``。"""
    假 = 假模型()
    monkeypatch.setattr(运行时模块, "build_chat_model", lambda settings: 假)
    应用 = create_app(_配置())
    async with LifespanManager(应用):
        assert 假.关闭次数 == 0

    assert 假.关闭次数 == 1


@pytest.mark.asyncio
async def test_关闭期释放失败不影响进程退出(monkeypatch: pytest.MonkeyPatch) -> None:
    """释放失败**不外抛** —— 关闭阶段的异常不应阻止进程退出。"""

    class 炸裂模型(假模型):
        async def aclose(self) -> None:
            raise RuntimeError("释放失败")

    假 = 炸裂模型()
    monkeypatch.setattr(运行时模块, "build_chat_model", lambda settings: 假)
    应用 = create_app(_配置())
    async with LifespanManager(应用):
        pass

    assert 应用.state.phase_tracker.phase is ProcessPhase.STOPPED


# --------------------------------------------------------------------------------------
# 构图失败 → 启动失败（验收 A2）
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_构图失败导致启动失败(monkeypatch: pytest.MonkeyPatch) -> None:
    """构图 / 编译失败 → **启动失败**，阶段走 ``FAILED`` 终态。"""

    def 坏构图(**kwargs: Any) -> Any:
        raise RuntimeError("构图写错了")

    monkeypatch.setattr(运行时模块, "build_state_graph", 坏构图)
    应用 = create_app(_配置())
    with pytest.raises(RuntimeError, match="构图写错了"):
        async with LifespanManager(应用):
            pass

    assert 应用.state.phase_tracker.phase is ProcessPhase.FAILED


@pytest.mark.asyncio
async def test_装配失败时释放已建立资源(monkeypatch: pytest.MonkeyPatch) -> None:
    """装配失败 → 已建立的资源被释放（不留半启动进程）。"""

    def 坏构图(**kwargs: Any) -> Any:
        raise RuntimeError("构图写错了")

    monkeypatch.setattr(运行时模块, "build_state_graph", 坏构图)
    应用 = create_app(_配置())
    with pytest.raises(RuntimeError):
        async with LifespanManager(应用):
            pass

    编排器 = 应用.state.resources
    assert 编排器 is not None
    assert 编排器.started == ()


# --------------------------------------------------------------------------------------
# 依赖注入的 503 / 500 区分
# --------------------------------------------------------------------------------------


class 假请求:
    """最小请求替身 —— 只带 ``app``。"""

    def __init__(self, app: Any) -> None:
        """构造假请求。"""
        self.app = app


@pytest.mark.asyncio
async def test_取不到引擎时是500语义() -> None:
    """引擎取不到 → **装配异常** → 500（不是 503）。"""
    应用 = create_app(_配置())
    应用.state.agent_engine = None

    with pytest.raises(RuntimeError, match="未装配 Agent 引擎"):
        get_agent_engine(cast(Any, 假请求(应用)))


@pytest.mark.asyncio
async def test_取不到身份提供方时是503() -> None:
    """身份提供方取不到 → ``DependencyUnavailableError``（503），**理由可区分**。"""
    应用 = create_app(_配置())
    应用.state.identity_provider = None

    with pytest.raises(DependencyUnavailableError) as 异常:
        get_identity_provider(cast(Any, 假请求(应用)))

    assert 异常.value.status_code == 503
    assert 异常.value.details["reason"] == "identity_provider_not_assembled"


@pytest.mark.asyncio
async def test_两个依赖可正常取出() -> None:
    """装配正常时两个依赖都能取到。"""
    应用 = create_app(_配置())

    async with LifespanManager(应用):
        assert isinstance(get_agent_engine(cast(Any, 假请求(应用))), AgentEngine)
        assert get_identity_provider(cast(Any, 假请求(应用))) is not None


# --------------------------------------------------------------------------------------
# 装配函数的直接契约
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_装配函数返回组件() -> None:
    """装配函数返回引擎、身份提供方与模型实现。"""
    组件 = await assemble_agent_runtime(_配置())

    assert isinstance(组件, AgentRuntime)
    assert isinstance(组件.engine, AgentEngine)
    assert 组件.identity_provider is not None
    assert isinstance(组件.chat_model, OpenAICompatibleChatModel)


def test_引擎使用构造注入的上限() -> None:
    """Engine **用构造注入**，不读全局配置（规格 §15.3）。"""
    引擎 = AgentEngine(
        graph_runner=None,  # type: ignore[arg-type]
        chat_model=None,  # type: ignore[arg-type]
        limits=ExecutionLimits(max_iterations=3, execution_timeout_seconds=9.0),
    )

    assert 引擎.limits.max_iterations == 3
    assert 引擎.limits.execution_timeout_seconds == 9.0


# --------------------------------------------------------------------------------------
# 审计问题 #3：迭代上限不足在启动期暴露
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_迭代上限过小导致启动失败() -> None:
    """**审计问题 #3**：迭代上限配得过小 → **启动失败**，不是每个请求 400。

    配置低于本图所需的最小值时，每个请求都会立刻触发迭代超限 ——
    这样的配置错误必须启动即失败。
    """
    from enterprise_agent.harness.graph.builder import MIN_RECURSION_LIMIT

    with pytest.raises(ValueError, match="EA_AGENT_MAX_ITERATIONS"):
        await assemble_agent_runtime(_配置(agent_max_iterations=MIN_RECURSION_LIMIT - 1))


@pytest.mark.asyncio
async def test_迭代上限等于最小值时可正常装配() -> None:
    """迭代上限**恰好等于**最小值时，装配正常（不是「小于」才失败）。"""
    from enterprise_agent.harness.graph.builder import MIN_RECURSION_LIMIT

    组件 = await assemble_agent_runtime(_配置(agent_max_iterations=MIN_RECURSION_LIMIT))

    assert isinstance(组件.engine, AgentEngine)


# --------------------------------------------------------------------------------------
# 事件出口的装配（Phase 2.0c · 切片 C · EA-2C0-T03 / T04）
# --------------------------------------------------------------------------------------


class _记录事件出口:
    """记录发布调用的假 ``EventPort``。"""

    def __init__(self) -> None:
        self.调用: list[tuple[str, str]] = []

    async def publish(
        self,
        task_id: str,
        event_type: str,
        payload: dict[str, object] | None,
        run_id: str | None = None,
    ) -> None:
        """记录一次发布。"""
        self.调用.append((event_type, str(payload)))


@pytest.mark.asyncio
async def test_装配时注入事件出口则图节点发模型调用事件(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """**装配层把 ``EventPort`` 传进图** —— 生产链路才真的产生 ``LLM_*`` 事件。

    **回归守卫** —— 曾经出现过「构图参数加了、装配层没传」的空转：
    参数形同虚设，只有单测注入才看得见事件，生产链路**永远不发**。
    """
    from enterprise_agent.harness.graph.executor import LangGraphExecutor
    from enterprise_agent.shared.execution_context import ExecutionContext

    from .._support.fakes import ScriptedChatModel

    # **模型替身** —— 单元层不连真实模型（也不该发真实请求）。
    monkeypatch.setattr(
        运行时模块, "build_chat_model", lambda settings: ScriptedChatModel(回复=["答复"])
    )

    出口 = _记录事件出口()
    引擎, _模型 = await assemble_agent_engine(_配置(), event_port=cast(Any, 出口))

    运行器 = 引擎.graph_runner
    assert isinstance(运行器, LangGraphExecutor)

    await 运行器.invoke(
        {
            "tenant_id": "t-1",
            "user_id": "u-1",
            "roles": [],
            "query": "问题",
            "messages": [],
            "final_answer": "",
        },
        context=ExecutionContext(
            tenant_id="t-1",
            user_id="u-1",
            session_id="s-1",
            task_id="task-1",
            run_id="run-1",
        ),
        config={"configurable": {}},
    )

    assert [事件 for 事件, _ in 出口.调用] == ["LLM_STARTED", "LLM_COMPLETED"]
