"""Agent 服务层的单元测试（Phase 1.0 · EA-1000-T11）。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from enterprise_agent.application.api.exceptions import (
    DependencyUnavailableError,
    status_for_exception,
)
from enterprise_agent.application.iam.identity import (
    AuthenticatedIdentity,
    IdentityProvider,
)
from enterprise_agent.application.services.agent_service import AgentService
from enterprise_agent.harness.engine.agent_engine import AgentExecutionResult
from enterprise_agent.integration.llm.contracts import TokenUsage
from enterprise_agent.integration.llm.errors import (
    LLMNotConfiguredError,
    LLMRateLimitedError,
    LLMUpstreamError,
)

pytestmark = pytest.mark.unit


class 假身份提供方:
    """返回固定身份的身份提供方。"""

    def __init__(self, 身份: AuthenticatedIdentity | None = None) -> None:
        """构造假提供方。"""
        self.身份 = 身份 or AuthenticatedIdentity(
            tenant_id="t-1",
            user_id="u-1",
            roles=("admin",),
            permissions=("read",),
        )
        self.调用次数 = 0
        #: 收到的 Bearer 令牌 —— 断言「令牌被透传到身份提供方」。
        self.收到的令牌: list[str | None] = []

    async def current_identity(
        self, bearer_token: str | None = None
    ) -> AuthenticatedIdentity:
        """返回固定身份。"""
        self.调用次数 += 1
        self.收到的令牌.append(bearer_token)
        return self.身份


class 假引擎:
    """记录调用并返回脚本结果的假引擎。"""

    def __init__(
        self,
        结果: AgentExecutionResult | None = None,
        异常: Exception | None = None,
    ) -> None:
        """构造假引擎。"""
        self.结果 = 结果 or AgentExecutionResult(answer="答复", model="gpt-4o-mini")
        self.异常 = 异常
        self.收到的上下文: list[Any] = []
        self.收到的查询: list[str] = []

    async def execute(self, execution_context: Any, query: str) -> AgentExecutionResult:
        """返回脚本结果，或抛出脚本异常。"""
        self.收到的上下文.append(execution_context)
        self.收到的查询.append(query)
        if self.异常 is not None:
            raise self.异常
        return self.结果


def _服务(
    引擎: 假引擎 | None = None,
    提供方: 假身份提供方 | None = None,
) -> AgentService:
    """构造被测服务。"""
    return AgentService(
        engine=引擎 or 假引擎(),  # type: ignore[arg-type]
        identity_provider=提供方 or 假身份提供方(),
    )


# --------------------------------------------------------------------------------------
# 编排顺序与上下文组装
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_编排四步() -> None:
    """身份 → 上下文 → Engine 调用 → 响应字典。"""
    提供方 = 假身份提供方()
    引擎 = 假引擎()
    服务 = _服务(引擎, 提供方)

    响应 = await 服务.execute(query="问题", request_id="req-1")

    assert 提供方.调用次数 == 1
    assert 引擎.收到的查询 == ["问题"]
    assert 响应["answer"] == "答复"
    assert 响应["request_id"] == "req-1"


@pytest.mark.asyncio
async def test_组装出的上下文字段正确() -> None:
    """上下文字段来自身份提供方与请求关联信息。"""
    引擎 = 假引擎()
    服务 = _服务(引擎)

    await 服务.execute(query="问题", request_id="req-9")

    上下文 = 引擎.收到的上下文[0]
    assert 上下文.tenant_id == "t-1"
    assert 上下文.user_id == "u-1"
    assert 上下文.roles == ("admin",)
    assert 上下文.permissions == ("read",)
    assert 上下文.request_id == "req-9"


@pytest.mark.asyncio
async def test_三个ID恒为None() -> None:
    """**三个 ID 恒为 ``None``**（规格 §9.2）。"""
    引擎 = 假引擎()
    服务 = _服务(引擎)

    await 服务.execute(query="问题", request_id="req-1")

    上下文 = 引擎.收到的上下文[0]
    assert 上下文.session_id is None
    assert 上下文.task_id is None
    assert 上下文.run_id is None


@pytest.mark.asyncio
async def test_metadata透传到上下文() -> None:
    """``metadata`` 从入参透传到上下文。"""
    引擎 = 假引擎()
    服务 = _服务(引擎)

    await 服务.execute(
        query="问题",
        request_id="req-1",
        metadata={"source": "cli-smoke-test"},
    )

    上下文 = 引擎.收到的上下文[0]
    assert dict(上下文.conversation_metadata) == {"source": "cli-smoke-test"}


@pytest.mark.asyncio
async def test_metadata缺省为空() -> None:
    """``metadata`` 缺省 → 空。"""
    引擎 = 假引擎()
    服务 = _服务(引擎)

    await 服务.execute(query="问题", request_id="req-1")

    assert dict(引擎.收到的上下文[0].conversation_metadata) == {}


# --------------------------------------------------------------------------------------
# 响应映射
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_响应映射正确() -> None:
    """答复、模型、用量被正确映射。"""
    引擎 = 假引擎(
        AgentExecutionResult(
            answer="答复",
            model="gpt-4o-mini",
            usage=TokenUsage(input_tokens=42, output_tokens=128, total_tokens=170),
            finish_reason="stop",
        )
    )
    服务 = _服务(引擎)

    响应 = await 服务.execute(query="问题", request_id="req-1")

    assert 响应["answer"] == "答复"
    assert 响应["model"] == "gpt-4o-mini"
    assert 响应["usage"] == {
        "input_tokens": 42,
        "output_tokens": 128,
        "total_tokens": 170,
    }


@pytest.mark.asyncio
async def test_usage为None时省略该字段() -> None:
    """``usage`` 为 ``None`` → **省略**该字段（不返回 ``null`` 占位）。"""
    引擎 = 假引擎(AgentExecutionResult(answer="答复", model="m"))
    服务 = _服务(引擎)

    响应 = await 服务.execute(query="问题", request_id="req-1")

    assert "usage" not in 响应


# --------------------------------------------------------------------------------------
# 异常处理
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_模型未配置翻译为依赖不可用() -> None:
    """**唯一例外**：``LLMNotConfiguredError`` → ``DependencyUnavailableError``（503）。"""
    引擎 = 假引擎(异常=LLMNotConfiguredError("未配置"))
    服务 = _服务(引擎)

    with pytest.raises(DependencyUnavailableError) as 异常:
        await 服务.execute(query="问题", request_id="req-1")

    assert status_for_exception(异常.value) == 503
    assert 异常.value.details["reason"] == "model_not_configured"


@pytest.mark.asyncio
async def test_其它模型异常不受影响() -> None:
    """**翻译不得扩大捕获范围** —— 其它异常原样上抛。"""
    for 异常类型 in (LLMUpstreamError, LLMRateLimitedError):
        引擎 = 假引擎(异常=异常类型("上游失败"))
        服务 = _服务(引擎)

        with pytest.raises(异常类型):
            await 服务.execute(query="问题", request_id="req-1")


@pytest.mark.asyncio
async def test_业务异常不被服务层捕获() -> None:
    """引擎抛出的业务异常**不被捕获或改写**。"""

    class _自定义异常(Exception):
        pass

    引擎 = 假引擎(异常=_自定义异常("炸了"))
    服务 = _服务(引擎)

    with pytest.raises(_自定义异常, match="炸了"):
        await 服务.execute(query="问题", request_id="req-1")


@pytest.mark.asyncio
async def test_身份异常原样上抛() -> None:
    """身份提供方抛出的异常原样上抛 —— 服务层不改写身份语义。"""

    class 炸裂提供方:
        async def current_identity(
            self, bearer_token: str | None = None
        ) -> AuthenticatedIdentity:
            raise RuntimeError("身份源炸了")

    服务 = AgentService(
        engine=假引擎(),  # type: ignore[arg-type]
        identity_provider=炸裂提供方(),  # type: ignore[arg-type]
    )

    with pytest.raises(RuntimeError, match="身份源炸了"):
        await 服务.execute(query="问题", request_id="req-1")


def test_服务层不做权限判定() -> None:
    """服务层**不做权限判定** —— 权限校验属 Tool Executor（Phase 4）。"""
    import ast
    import pathlib

    import enterprise_agent.application.services as 服务包

    根 = pathlib.Path(服务包.__file__).parent
    for 路径 in sorted(根.rglob("*.py")):
        源码 = 路径.read_text(encoding="utf-8")
        树 = ast.parse(源码)
        for 节点 in ast.walk(树):
            if isinstance(节点, ast.FunctionDef):
                名称 = 节点.name
                assert "权限" not in 名称 and "permission" not in 名称.lower(), (
                    f"{路径.name} 的 {名称} 疑似在做权限判定"
                )


def test_身份提供方协议成员集() -> None:
    """身份提供方协议只有一个成员。"""
    成员 = {
        名称
        for 名称 in dir(IdentityProvider)
        if not 名称.startswith("_") and callable(getattr(IdentityProvider, 名称, None))
    }

    assert 成员 == {"current_identity"}


def test_上下文metadata类型为映射() -> None:
    """上下文里的 metadata 是映射而非普通可变字典。"""
    from enterprise_agent.shared.execution_context import ExecutionContext

    上下文 = ExecutionContext(
        tenant_id="t",
        user_id="u",
        conversation_metadata={"a": 1},
    )

    assert isinstance(上下文.conversation_metadata, Mapping)
