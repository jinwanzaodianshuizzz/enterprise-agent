"""Agent 端点的集成测试（Phase 1.0 · EA-1000-T13）。

**本票用「假依赖注入」验证路由层映射**（假 Engine / 假身份提供方）——
完整装配下的端到端链路留给 T14，**两票不重复测同一件事**。

**进程内 ASGI 调用**（既有 ``tests/_support/asgi.py``）—— 不起 uvicorn、
不占端口。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI

from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.iam.identity import AuthenticatedIdentity
from enterprise_agent.harness.engine.agent_engine import AgentExecutionResult
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.integration.llm.contracts import TokenUsage
from enterprise_agent.integration.llm.errors import (
    LLMNotConfiguredError,
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUpstreamError,
)

from ..._support.asgi import asgi_client

pytestmark = pytest.mark.integration

_执行路径 = "/api/v1/agent/execute"


class 假引擎:
    """返回脚本结果的假引擎。"""

    def __init__(
        self,
        结果: AgentExecutionResult | None = None,
        异常: Exception | None = None,
    ) -> None:
        """构造假引擎。"""
        self.结果 = 结果 or AgentExecutionResult(
            answer="答复内容",
            model="gpt-4o-mini",
            usage=TokenUsage(input_tokens=42, output_tokens=128, total_tokens=170),
            finish_reason="stop",
        )
        self.异常 = 异常
        self.收到的查询: list[str] = []
        self.收到的上下文: list[Any] = []

    async def execute(self, execution_context: Any, query: str) -> AgentExecutionResult:
        """返回脚本结果，或抛出脚本异常。"""
        self.收到的上下文.append(execution_context)
        self.收到的查询.append(query)
        if self.异常 is not None:
            raise self.异常
        return self.结果


class 假身份提供方:
    """返回固定身份的身份提供方。"""

    async def current_identity(
        self, bearer_token: str | None = None
    ) -> AuthenticatedIdentity:
        """返回固定身份。"""
        del bearer_token
        return AuthenticatedIdentity(tenant_id="t-1", user_id="u-1", roles=("admin",))


def _应用(
    *,
    引擎: 假引擎 | None = None,
    身份提供方: Any | None = None,
    查询上限: int = 4000,
) -> FastAPI:
    """构造一个装配了假依赖的应用实例（**不进入 lifespan**）。"""
    配置 = Settings(
        environment="development",
        agent_max_query_length=查询上限,
        dev_identity_tenant_id="t-1",
        dev_identity_user_id="u-1",
    )
    应用 = create_app(配置)
    应用.state.agent_engine = 引擎 or 假引擎()
    应用.state.identity_provider = 身份提供方 if 身份提供方 is not None else 假身份提供方()
    return 应用


@pytest.fixture
def 引擎() -> 假引擎:
    """默认假引擎。"""
    return 假引擎()


@pytest.fixture
def 应用(引擎: 假引擎) -> FastAPI:
    """装配了假依赖的应用实例 —— **每个用例一份**（避免状态互相影响）。"""
    return _应用(引擎=引擎)


# --------------------------------------------------------------------------------------
# 200
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_端点正常返回(应用: FastAPI) -> None:
    """**场景 #1**：响应字段齐全；``request_id`` 与响应头一致。"""
    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(_执行路径, json={"query": "公司的年假政策是什么？"})

    assert 响应.status_code == 200
    数据 = 响应.json()
    assert 数据["answer"] == "答复内容"
    assert 数据["model"] == "gpt-4o-mini"
    assert 数据["usage"] == {
        "input_tokens": 42,
        "output_tokens": 128,
        "total_tokens": 170,
    }
    assert 数据["request_id"] == 响应.headers["X-Request-ID"]


@pytest.mark.asyncio
async def test_用量缺失时响应省略usage字段() -> None:
    """``usage`` 为 ``None`` → 响应中**省略**该字段（不返回 ``null``）。"""
    客户端应用 = _应用(引擎=假引擎(AgentExecutionResult(answer="答复", model="m")))
    async with asgi_client(客户端应用) as 本客户端:
        响应 = await 本客户端.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 200
    assert "usage" not in 响应.json()


@pytest.mark.asyncio
async def test_元数据透传(引擎: 假引擎) -> None:
    """``metadata`` 从请求体透传到执行上下文。"""
    async with asgi_client(_应用(引擎=引擎)) as 客户端对象:
        await 客户端对象.post(
            _执行路径,
            json={"query": "问题", "metadata": {"source": "cli-smoke-test"}},
        )

    上下文 = 引擎.收到的上下文[0]
    assert dict(上下文.conversation_metadata) == {"source": "cli-smoke-test"}


# --------------------------------------------------------------------------------------
# 422
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_query缺失返回422(应用: FastAPI) -> None:
    """**场景 #2**：``query`` 缺失 → 422 错误信封。"""
    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(_执行路径, json={})

    assert 响应.status_code == 422
    错误 = 响应.json()["error"]
    assert 错误["code"] == "VALIDATION_ERROR"
    assert 错误["category"] == "VALIDATION_ERROR"
    assert 错误["request_id"] == 响应.headers["X-Request-ID"]


@pytest.mark.asyncio
async def test_query类型错返回422(应用: FastAPI) -> None:
    """``query`` 类型错 → 422。"""
    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(_执行路径, json={"query": 123})

    assert 响应.status_code == 422


@pytest.mark.asyncio
async def test_query超长返回422() -> None:
    """**场景 #3**：``query`` 超长 → 422 错误信封。"""
    async with asgi_client(_应用(查询上限=10)) as 客户端对象:
        响应 = await 客户端对象.post(_执行路径, json={"query": "长" * 20})

    assert 响应.status_code == 422
    错误 = 响应.json()["error"]
    assert 错误["code"] == "VALIDATION_ERROR"


# --------------------------------------------------------------------------------------
# 400
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_query全空白返回400(应用: FastAPI) -> None:
    """**场景 #4**：``query`` 全空白 → **400**（不是 422）。

    ⚠️ 422 与 400 的判定口径**不得互相吞掉** —— 空白串若在 pydantic 层
    被 strip 后判空，就会落成 422，与规格冲突。
    """
    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(_执行路径, json={"query": "   "})

    assert 响应.status_code == 400
    错误 = 响应.json()["error"]
    assert 错误["code"] == "VALIDATION_ERROR"
    assert 错误["category"] == "VALIDATION_ERROR"


# --------------------------------------------------------------------------------------
# 503
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_身份提供方未装配返回503() -> None:
    """**场景 #5**：身份提供方未装配 → 503，**理由可区分**。"""
    应用 = _应用()
    应用.state.identity_provider = None

    async with asgi_client(应用) as 客户端对象:
        响应 = await 客户端对象.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 503
    错误 = 响应.json()["error"]
    assert 错误["code"] == "DEPENDENCY_UNAVAILABLE"
    assert 错误["category"] == "UPSTREAM_ERROR"


@pytest.mark.asyncio
async def test_模型未配置返回503且理由可区分() -> None:
    """模型接入参数未配置 → 503，**理由与「身份未装配」可区分**。"""
    应用 = _应用(引擎=假引擎(异常=LLMNotConfiguredError("未配置")))

    async with asgi_client(应用) as 客户端对象:
        响应 = await 客户端对象.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 503
    assert 响应.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"

    # 「身份未装配」的 503 与「模型未配置」的 503 —— **理由不同**。
    应用2 = _应用()
    应用2.state.identity_provider = None
    async with asgi_client(应用2) as 客户端2:
        响应2 = await 客户端2.post(_执行路径, json={"query": "问题"})

    assert 响应2.status_code == 响应.status_code == 503
    assert 响应2.json()["error"]["message"] != 响应.json()["error"]["message"]


# --------------------------------------------------------------------------------------
# 上游错误映射
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_模型上游失败返回502() -> None:
    """**场景 #6**：上游失败 → 502。"""
    应用 = _应用(引擎=假引擎(异常=LLMUpstreamError("上游失败")))

    async with asgi_client(应用) as 客户端对象:
        响应 = await 客户端对象.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 502
    错误 = 响应.json()["error"]
    assert 错误["code"] == "MODEL_UPSTREAM_ERROR"
    assert 错误["category"] == "UPSTREAM_ERROR"


@pytest.mark.asyncio
async def test_模型超时返回504() -> None:
    """**场景 #7**：模型超时 → 504。"""
    应用 = _应用(引擎=假引擎(异常=LLMTimeoutError("超时")))

    async with asgi_client(应用) as 客户端对象:
        响应 = await 客户端对象.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 504
    错误 = 响应.json()["error"]
    assert 错误["code"] == "MODEL_TIMEOUT"
    assert 错误["category"] == "TIMEOUT"


@pytest.mark.asyncio
async def test_模型限流返回429() -> None:
    """**场景 #8**：模型被限流 → 429。"""
    应用 = _应用(引擎=假引擎(异常=LLMRateLimitedError("限流")))

    async with asgi_client(应用) as 客户端对象:
        响应 = await 客户端对象.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 429
    错误 = 响应.json()["error"]
    assert 错误["code"] == "MODEL_RATE_LIMITED"
    assert 错误["category"] == "RATE_LIMITED"


@pytest.mark.asyncio
async def test_迭代超限返回400() -> None:
    """图迭代超限 → 400（``VALIDATION_ERROR``）。"""
    from enterprise_agent.harness.graph.errors import AgentMaxIterationsExceededError

    应用 = _应用(引擎=假引擎(异常=AgentMaxIterationsExceededError("超限")))

    async with asgi_client(应用) as 客户端对象:
        响应 = await 客户端对象.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 400
    assert 响应.json()["error"]["code"] == "AGENT_MAX_ITERATIONS_EXCEEDED"


@pytest.mark.asyncio
async def test_总执行超时返回504() -> None:
    """总执行超时 → 504。"""
    from enterprise_agent.harness.engine.errors import AgentExecutionTimeoutError

    应用 = _应用(引擎=假引擎(异常=AgentExecutionTimeoutError("总超时")))

    async with asgi_client(应用) as 客户端对象:
        响应 = await 客户端对象.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 504
    assert 响应.json()["error"]["code"] == "AGENT_EXECUTION_TIMEOUT"


# --------------------------------------------------------------------------------------
# 场景 #21：既有路由不受影响
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_既有探针与版本路由不受影响(应用: FastAPI) -> None:
    """**场景 #21**：``/health/live``、``/health/ready`` 与版本路由行为不变。"""
    async with asgi_client(应用) as 客户端:
        存活 = await 客户端.get("/health/live")
        就绪 = await 客户端.get("/health/ready")
        版本 = await 客户端.get("/api/v1")

    assert 存活.status_code == 200
    assert 存活.json()["phase"] in {"INITIALIZING", "SERVING"}
    assert 就绪.status_code in {200, 503}
    assert 版本.status_code == 200
    assert 版本.json()["api_version"] == "v1"


# --------------------------------------------------------------------------------------
# 请求体契约
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_多余字段被忽略(应用: FastAPI) -> None:
    """**裁决 #4**：请求体携带身份字段 → **被忽略**，不报错也不生效。"""
    async with asgi_client(应用) as 客户端:
        响应 = await 客户端.post(
            _执行路径,
            json={
            "query": "问题",
            "tenant_id": "伪造租户",
            "user_id": "伪造用户",
            "roles": ["root"],
        },
        )

    assert 响应.status_code == 200


@pytest.mark.asyncio
async def test_元数据超限返回422() -> None:
    """``metadata`` 超限 → 422。"""
    async with asgi_client(_应用()) as 客户端对象:
        响应 = await 客户端对象.post(
            _执行路径,
            json={"query": "问题", "metadata": {"k" * 100: "v"}},
        )

    assert 响应.status_code == 422


@pytest.mark.asyncio
async def test_元数据条目数超限返回422() -> None:
    """``metadata`` 条目数超限 → 422。"""
    async with asgi_client(_应用()) as 客户端对象:
        响应 = await 客户端对象.post(
            _执行路径,
            json={"query": "问题", "metadata": {f"k{序}": "v" for 序 in range(40)}},
        )

    assert 响应.status_code == 422
