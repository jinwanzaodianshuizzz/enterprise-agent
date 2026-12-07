"""Agent 端到端集成测试（Phase 1.0 · EA-1000-T14）。

**完整装配**下的端到端验收：真实的应用工厂 + 真实的启动期构图编译 +
真实的图执行 + 假的模型实现（替身只在 ``backend/tests/`` 内）。

路由层的映射用例在 T13 —— **两票不重复测同一件事**。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from langchain_core.messages import BaseMessage

from enterprise_agent.application import agent_runtime as 运行时模块
from enterprise_agent.application.api.app import create_app
from enterprise_agent.harness.graph.executor import LangGraphExecutor
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.integration.llm.contracts import ChatResponse
from enterprise_agent.integration.llm.errors import (
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUpstreamError,
)

from ..._support.asgi import asgi_client
from ..._support.fakes import ScriptedChatModel

pytestmark = pytest.mark.integration

_执行路径 = "/api/v1/agent/execute"


class 回显模型:
    """把最后一条用户消息原样回显的假模型 —— 用于断言**状态隔离**。"""

    def __init__(self) -> None:
        """构造回显模型。"""
        self.收到的消息: list[list[BaseMessage]] = []
        self.关闭次数 = 0

    async def generate(
        self,
        *,
        messages: list[BaseMessage],
        model: str,
        timeout_seconds: float,
    ) -> ChatResponse:
        """回显最后一条用户消息的内容。"""
        self.收到的消息.append(list(messages))
        内容 = ""
        for 项 in reversed(messages):
            if getattr(项, "type", "") == "human":
                内容 = str(项.content)
                break
        return ChatResponse(content=f"答复：{内容}", model=model)

    async def aclose(self) -> None:
        """记录释放调用。"""
        self.关闭次数 += 1


class 抛错模型:
    """按脚本抛出指定异常的假模型。"""

    def __init__(self, 异常: Exception) -> None:
        """构造抛错模型。"""
        self.异常 = 异常

    async def generate(self, **kwargs: Any) -> ChatResponse:
        """抛出脚本异常。"""
        raise self.异常

    async def aclose(self) -> None:
        """记录释放调用（无操作）。"""
        return None


@asynccontextmanager
async def _完整应用(
    模型: Any | None = None,
    **设置覆盖: Any,
) -> AsyncIterator[FastAPI]:
    """构造**完整装配**的应用（进入 lifespan，走真实的构图与编译）。

    :param 模型: 替换模型实现的替身；``None`` 时用真实实现。
    :param 设置覆盖: 追加的进程配置覆盖项。
    """
    基础: dict[str, Any] = {
        "environment": "development",
        "dev_identity_tenant_id": "t-1",
        "dev_identity_user_id": "u-1",
        "model_name": "gpt-4o-mini",
        "model_base_url": "https://api.example.com/v1",
    }
    基础.update(设置覆盖)
    设置 = Settings(**基础)
    应用 = create_app(设置)

    原构造 = 运行时模块.build_chat_model
    if 模型 is not None:
        运行时模块.build_chat_model = lambda settings: 模型  # type: ignore[assignment]
    try:
        async with LifespanManager(应用):
            yield 应用
    finally:
        运行时模块.build_chat_model = 原构造  # type: ignore[assignment]


# --------------------------------------------------------------------------------------
# 场景 #1：端点正常返回
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_端点正常返回() -> None:
    """**场景 #1**：完整装配下端点返回一次完整的模型答复。"""
    模型 = ScriptedChatModel(回复=["完整答复"])

    async with _完整应用(模型) as 应用, asgi_client(应用) as 客户端:
        响应 = await 客户端.post(_执行路径, json={"query": "公司的年假政策是什么？"})

    assert 响应.status_code == 200
    数据 = 响应.json()
    assert 数据["answer"] == "完整答复"
    assert 数据["model"]
    assert 数据["usage"]["total_tokens"] == 3
    assert 数据["request_id"] == 响应.headers["X-Request-ID"]


@pytest.mark.asyncio
async def test_答复恒非空() -> None:
    """答复**恒非空** —— 图与 Engine 双重保证。"""
    模型 = ScriptedChatModel(回复=["答复"])

    async with _完整应用(模型) as 应用, asgi_client(应用) as 客户端:
        响应 = await 客户端.post(_执行路径, json={"query": "问题"})

    assert 响应.json()["answer"].strip() != ""


# --------------------------------------------------------------------------------------
# 场景 #5 与模型未配置
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_身份提供方未装配返回503() -> None:
    """**场景 #5**：身份提供方未装配 → **503** + 可区分理由。"""
    async with _完整应用(ScriptedChatModel(回复=["答复"])) as 应用:
        应用.state.identity_provider = None
        async with asgi_client(应用) as 客户端:
            响应 = await 客户端.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 503
    assert 响应.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"


@pytest.mark.asyncio
async def test_模型未配置返回503且理由与身份可区分() -> None:
    """模型接入参数未配置 → 503，**理由与「身份未装配」可区分**。"""
    # **真实**模型实现 + 空 base_url → 实例处于「未配置」状态。
    async with _完整应用(model_base_url="", model_name="") as 应用, asgi_client(应用) as 客户端:
        模型未配置响应 = await 客户端.post(_执行路径, json={"query": "问题"})

    assert 模型未配置响应.status_code == 503
    assert 模型未配置响应.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"

    async with _完整应用(ScriptedChatModel(回复=["答复"])) as 应用:
        应用.state.identity_provider = None
        async with asgi_client(应用) as 客户端:
            身份未装配响应 = await 客户端.post(_执行路径, json={"query": "问题"})

    assert 身份未装配响应.status_code == 503
    assert (
        身份未装配响应.json()["error"]["message"]
        != 模型未配置响应.json()["error"]["message"]
    )


# --------------------------------------------------------------------------------------
# 场景 #6 / #7 / #8：上游错误
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_模型上游失败返回502() -> None:
    """**场景 #6**：上游 500 → **502**。"""
    async with _完整应用(抛错模型(LLMUpstreamError("上游失败"))) as 应用, asgi_client(
        应用
    ) as 客户端:
        响应 = await 客户端.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 502
    assert 响应.json()["error"]["code"] == "MODEL_UPSTREAM_ERROR"


@pytest.mark.asyncio
async def test_模型超时返回504() -> None:
    """**场景 #7**：模型超时 → **504**。"""
    async with _完整应用(抛错模型(LLMTimeoutError("超时"))) as 应用, asgi_client(
        应用
    ) as 客户端:
        响应 = await 客户端.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 504
    assert 响应.json()["error"]["code"] == "MODEL_TIMEOUT"


@pytest.mark.asyncio
async def test_模型限流返回429() -> None:
    """**场景 #8**：模型被限流 → **429**。"""
    async with _完整应用(抛错模型(LLMRateLimitedError("限流"))) as 应用, asgi_client(
        应用
    ) as 客户端:
        响应 = await 客户端.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 429
    assert 响应.json()["error"]["code"] == "MODEL_RATE_LIMITED"


# --------------------------------------------------------------------------------------
# 场景 #13 / #14：并发与状态隔离
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_五路并发互不干扰() -> None:
    """**场景 #13**：同一图实例 **5 路并发** → 各请求的上下文与 state 互不干扰。"""
    模型 = 回显模型()

    async with _完整应用(模型) as 应用, asgi_client(应用) as 客户端:

        async def _一次(序号: int) -> str:
            响应 = await 客户端.post(_执行路径, json={"query": f"问题-{序号}"})
            assert 响应.status_code == 200
            return str(响应.json()["answer"])

        结果 = await asyncio.gather(*(_一次(序号) for 序号 in range(5)))

    assert 结果 == [f"答复：问题-{序号}" for 序号 in range(5)]


@pytest.mark.asyncio
async def test_第二次调用看不到第一次的消息() -> None:
    """**场景 #14**：第二次调用**看不到**第一次的 ``messages``（无 Checkpointer）。"""
    模型 = 回显模型()

    async with _完整应用(模型) as 应用, asgi_client(应用) as 客户端:
        第一次 = await 客户端.post(_执行路径, json={"query": "问题一"})
        第二次 = await 客户端.post(_执行路径, json={"query": "问题二"})

    assert 第一次.status_code == 第二次.status_code == 200
    assert 第二次.json()["answer"] == "答复：问题二"

    # 每次调用时模型看到的消息序列都是 **system + user** 两条 ——
    # assistant 消息是**这次调用之后**才追加的。
    assert all(len(项) == 2 for 项 in 模型.收到的消息)


@pytest.mark.asyncio
async def test_编译产物跨请求复用() -> None:
    """**验收 A3**：编译产物**跨请求复用** —— 每次请求不重新编译。

    **审计问题 #11**：原断言是**空断言** —— ``app.state.agent_engine``
    在进程内恒为同一对象（``app.state`` 不按请求重绑），它证明不了
    「每请求不重新 compile」。

    这里断言**真正的验收点**：编译产物的**身份**在两次请求前后不变 ——
    重新编译会产出**新产物**，身份即变。
    """
    模型 = ScriptedChatModel(回复=["答复"])

    async with _完整应用(模型) as 应用:
        第一次引擎 = 应用.state.agent_engine
        执行器 = 第一次引擎.graph_runner
        assert isinstance(执行器, LangGraphExecutor)
        第一次产物 = 执行器.compiled_graph

        async with asgi_client(应用) as 客户端:
            await 客户端.post(_执行路径, json={"query": "问题一"})
            await 客户端.post(_执行路径, json={"query": "问题二"})

        # **同一个引擎实例**服务了两次请求 —— 图没有按请求重建。
        assert 应用.state.agent_engine is 第一次引擎
        # 编译产物的**身份不变** ⇒ 每请求**没有**重新编译。
        assert 第一次产物 is not None
        assert 执行器.compiled_graph is 第一次产物


# --------------------------------------------------------------------------------------
# 场景 #21：既有路由不受影响
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_既有探针与版本路由不受影响() -> None:
    """**场景 #21**：``/health/live``、``/health/ready`` 与版本路由行为不变。"""
    async with _完整应用(ScriptedChatModel(回复=["答复"])) as 应用, asgi_client(应用) as 客户端:
        存活 = await 客户端.get("/health/live")
        就绪 = await 客户端.get("/health/ready")
        版本 = await 客户端.get("/api/v1")

    assert 存活.status_code == 200
    assert 存活.json()["phase"] == "SERVING"
    assert 就绪.status_code in {200, 503}
    assert 版本.status_code == 200
    assert 版本.json()["api_version"] == "v1"


# --------------------------------------------------------------------------------------
# 关闭期释放
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_关闭期释放模型客户端() -> None:
    """关闭期模型的 HTTP 客户端被释放。"""
    模型 = ScriptedChatModel(回复=["答复"])

    async with _完整应用(模型):
        assert 模型.关闭次数 == 0

    assert 模型.关闭次数 == 1
