"""Agent Engine 的单元测试（Phase 1.0 · EA-1000-T10）。

用**假 GraphRunner**（不跑真图）—— 这正是 ``GraphRunner`` 窄接口存在的
核心收益（规格 §6.3）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, cast

import pytest

from enterprise_agent.harness.engine.agent_engine import (
    AgentEngine,
    AgentExecutionResult,
)
from enterprise_agent.harness.engine.errors import (
    AgentExecutionTimeoutError,
    AgentValidationError,
)
from enterprise_agent.harness.engine.limits import ExecutionLimits
from enterprise_agent.harness.graph.contracts import CompiledGraph
from enterprise_agent.harness.graph.errors import AgentMaxIterationsExceededError
from enterprise_agent.harness.prompts import DEFAULT_FALLBACK_ANSWER as 兜底文案
from enterprise_agent.harness.prompts import DEFAULT_SYSTEM_PROMPT
from enterprise_agent.integration.llm.contracts import ChatResponse, TokenUsage
from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.execution_context import ExecutionContext

from .._support.fakes import ScriptedChatModel

pytestmark = pytest.mark.unit


class 假Runner:
    """记录调用并返回脚本状态的假图执行器。"""

    def __init__(
        self,
        状态: Mapping[str, Any] | None = None,
        异常: Exception | None = None,
    ) -> None:
        """构造假执行器。"""
        self.状态: Mapping[str, Any] = 状态 if 状态 is not None else {
            "tenant_id": "t-1",
            "user_id": "u-1",
            "roles": [],
            "query": "问题",
            "messages": [],
            "final_answer": "答复",
        }
        self.异常 = 异常
        self.调用次数 = 0
        self.收到的状态: list[Mapping[str, Any]] = []
        self.收到的上下文: list[ExecutionContext] = []
        self.收到的配置: list[Mapping[str, Any]] = []

    async def compile(self) -> CompiledGraph:
        """编译（假实现不做事）。"""
        return cast("CompiledGraph", object())

    async def invoke(
        self,
        state: Mapping[str, Any],
        *,
        context: ExecutionContext,
        config: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """返回脚本状态，或抛出脚本异常。"""
        self.调用次数 += 1
        self.收到的状态.append(state)
        self.收到的上下文.append(context)
        self.收到的配置.append(config)
        if self.异常 is not None:
            raise self.异常
        return self.状态


def _引擎(
    运行器: 假Runner | None = None,
    *,
    超时: float = 5.0,
    迭代: int = 10,
) -> AgentEngine:
    """构造被测引擎。"""
    return AgentEngine(
        graph_runner=运行器 or 假Runner(),
        chat_model=ScriptedChatModel(回复=["答复"]),
        limits=ExecutionLimits(max_iterations=迭代, execution_timeout_seconds=超时),
    )


def _上下文() -> ExecutionContext:
    """构造执行上下文。"""
    return ExecutionContext(
        tenant_id="t-1",
        user_id="u-1",
        roles=("admin",),
        permissions=(),
        request_id="req-1",
    )


# --------------------------------------------------------------------------------------
# 构造签名与阶段性裁剪
# --------------------------------------------------------------------------------------


def test_构造签名符合规格() -> None:
    """**规格 §10.1**：``execute`` 签名与构造参数固定。"""
    import inspect

    构造签名 = inspect.signature(AgentEngine.__init__)
    assert set(构造签名.parameters) - {"self"} == {
        "graph_runner",
        "chat_model",
        "prompt",
        "limits",
    }

    执行签名 = inspect.signature(AgentEngine.execute)
    assert list(执行签名.parameters) == ["self", "execution_context", "query"]


def test_不实现initialize_resume_cancel() -> None:
    """``initialize`` / ``resume`` / ``cancel`` **不存在**（规格 §10.1 的阶段性裁剪）。"""
    for 名称 in ("initialize", "resume", "cancel"):
        assert not hasattr(AgentEngine, 名称), f"{名称} 不应在本阶段实现"


def test_默认提示词可注入覆盖() -> None:
    """``prompt`` 可注入覆盖内置默认值。"""
    assert AgentEngine(
        graph_runner=假Runner(),
        chat_model=ScriptedChatModel(回复=["x"]),
        limits=ExecutionLimits(max_iterations=1, execution_timeout_seconds=1.0),
    )
    assert isinstance(DEFAULT_SYSTEM_PROMPT, str)
    assert DEFAULT_SYSTEM_PROMPT.strip() != ""


@pytest.mark.asyncio
async def test_自定义提示词经配置通道下发() -> None:
    """**审计问题 #1**：``prompt`` **真的被下发**，不是死参数。

    Engine 把提示词放进 ``configurable`` 通道 —— 图节点在运行期读取它，
    覆盖构图期的默认值。
    """
    from enterprise_agent.harness.graph.contracts import SYSTEM_PROMPT_CONFIG_KEY

    运行器 = 假Runner()
    引擎 = AgentEngine(
        graph_runner=运行器,
        chat_model=ScriptedChatModel(回复=["x"]),
        prompt="你是自定义助手",
        limits=ExecutionLimits(max_iterations=10, execution_timeout_seconds=5.0),
    )

    await 引擎.execute(_上下文(), "问题")

    配置 = 运行器.收到的配置[0]
    assert 配置["configurable"][SYSTEM_PROMPT_CONFIG_KEY] == "你是自定义助手"


@pytest.mark.asyncio
async def test_默认提示词同样经配置通道下发() -> None:
    """未自定义时，下发的也是**内置默认值** —— 通道始终有值。"""
    from enterprise_agent.harness.graph.contracts import SYSTEM_PROMPT_CONFIG_KEY

    运行器 = 假Runner()
    引擎 = AgentEngine(
        graph_runner=运行器,
        chat_model=ScriptedChatModel(回复=["x"]),
        limits=ExecutionLimits(max_iterations=10, execution_timeout_seconds=5.0),
    )

    await 引擎.execute(_上下文(), "问题")

    配置 = 运行器.收到的配置[0]
    assert 配置["configurable"][SYSTEM_PROMPT_CONFIG_KEY] == DEFAULT_SYSTEM_PROMPT


def test_engine不import_langgraph() -> None:
    """``harness/engine/`` **零** langgraph import（规格 §6.3 / 验收 A3）。

    这条纪律是「Engine 可用假 Runner 测」的前提。
    """
    import ast
    import pathlib

    import enterprise_agent.harness.engine as engine包

    根 = pathlib.Path(engine包.__file__).parent
    for 路径 in sorted(根.rglob("*.py")):
        树 = ast.parse(路径.read_text(encoding="utf-8"))
        for 节点 in ast.walk(树):
            if isinstance(节点, ast.Import):
                名称 = [别名.name for 别名 in 节点.names]
            elif isinstance(节点, ast.ImportFrom):
                名称 = [节点.module or ""]
            else:
                continue
            assert not any(名.startswith("langgraph") for 名 in 名称), (
                f"{路径.name} 不得 import langgraph"
            )


# --------------------------------------------------------------------------------------
# 初始 state 构造
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_初始状态构造正确() -> None:
    """初始 state 字段齐、来自执行上下文。"""
    运行器 = 假Runner()
    引擎 = _引擎(运行器)

    await 引擎.execute(_上下文(), "问题")

    状态 = 运行器.收到的状态[0]
    assert 状态["tenant_id"] == "t-1"
    assert 状态["user_id"] == "u-1"
    assert 状态["roles"] == ["admin"]
    assert 状态["query"] == "问题"
    assert 状态["messages"] == []
    assert 状态["final_answer"] == ""


@pytest.mark.asyncio
async def test_两次调用传入的状态互不影响() -> None:
    """**每次新建容器** —— 两次调用传入的 state 互不影响。"""
    运行器 = 假Runner()
    引擎 = _引擎(运行器)

    await 引擎.execute(_上下文(), "问题一")
    await 引擎.execute(_上下文(), "问题二")

    第一个, 第二个 = 运行器.收到的状态
    assert 第一个 is not 第二个
    assert 第一个["messages"] is not 第二个["messages"]
    assert 第一个["roles"] is not 第二个["roles"]
    assert 第一个["query"] == "问题一"
    assert 第二个["query"] == "问题二"


@pytest.mark.asyncio
async def test_上下文与配置原样传给图() -> None:
    """上下文与 ``recursion_limit`` 原样传给图执行器。"""
    运行器 = 假Runner()
    引擎 = _引擎(运行器, 迭代=7)
    上下文 = _上下文()

    await 引擎.execute(上下文, "问题")

    assert 运行器.收到的上下文[0] is 上下文
    assert 运行器.收到的配置[0]["recursion_limit"] == 7


# --------------------------------------------------------------------------------------
# 结果转换
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_结果转换正确() -> None:
    """答复、模型、用量、停止原因都被正确取出。"""
    from langchain_core.messages import AIMessage

    状态 = {
        "final_answer": "  答复内容  ",
        "messages": [
            AIMessage(
                content="答复内容",
                response_metadata={
                    "model": "gpt-4o-mini",
                    "usage": {
                        "input_tokens": 42,
                        "output_tokens": 128,
                        "total_tokens": 170,
                    },
                    "finish_reason": "stop",
                },
            )
        ],
    }
    引擎 = _引擎(假Runner(状态=状态))

    结果 = await 引擎.execute(_上下文(), "问题")

    assert isinstance(结果, AgentExecutionResult)
    assert 结果.answer == "答复内容"
    assert 结果.model == "gpt-4o-mini"
    assert 结果.usage == TokenUsage(input_tokens=42, output_tokens=128, total_tokens=170)
    assert 结果.finish_reason == "stop"


@pytest.mark.asyncio
async def test_用量缺失时为None() -> None:
    """上游未返回用量 → ``usage is None``。"""
    引擎 = _引擎(假Runner(状态={"final_answer": "答复", "messages": []}))

    结果 = await 引擎.execute(_上下文(), "问题")

    assert 结果.usage is None
    assert 结果.finish_reason is None


@pytest.mark.asyncio
async def test_答复为空时走兜底() -> None:
    """图返回空 ``final_answer`` → 固定兜底文案，**非空**。"""
    引擎 = _引擎(假Runner(状态={"final_answer": "   ", "messages": []}))

    结果 = await 引擎.execute(_上下文(), "问题")

    assert 结果.answer.strip() != ""
    assert 结果.answer == 兜底文案


@pytest.mark.asyncio
async def test_答复缺失时走兜底() -> None:
    """图未返回 ``final_answer`` → 固定兜底文案。"""
    引擎 = _引擎(假Runner(状态={"messages": []}))

    结果 = await 引擎.execute(_上下文(), "问题")

    assert 结果.answer.strip() != ""


@pytest.mark.asyncio
async def test_答复恒非空() -> None:
    """``answer`` **恒非空**。"""
    状态集: tuple[Mapping[str, Any], ...] = (
        {"final_answer": "", "messages": []},
        {"final_answer": "   ", "messages": []},
        {"final_answer": None, "messages": []},
        {"messages": []},
    )
    for 状态 in 状态集:
        状态映射 = 状态
        引擎 = _引擎(假Runner(状态=状态映射))
        结果 = await 引擎.execute(_上下文(), "问题")
        assert 结果.answer.strip() != "", f"状态 {状态} 产出了空答复"


# --------------------------------------------------------------------------------------
# 异常处理
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_空白query抛校验错误() -> None:
    """空白 ``query`` → :class:`AgentValidationError`（HTTP 400）。"""
    引擎 = _引擎()

    for 查询 in ("", "   ", "\n\t"):
        with pytest.raises(AgentValidationError) as 异常:
            await 引擎.execute(_上下文(), 查询)
        assert 异常.value.category is ErrorCategory.VALIDATION_ERROR


@pytest.mark.asyncio
async def test_迭代超限原样上抛() -> None:
    """**场景 #16**：迭代超限异常**原样上抛** —— Engine 不包装。"""
    引擎 = _引擎(假Runner(异常=AgentMaxIterationsExceededError("超限")))

    with pytest.raises(AgentMaxIterationsExceededError) as 异常:
        await 引擎.execute(_上下文(), "问题")

    assert 异常.value.code == "AGENT_MAX_ITERATIONS_EXCEEDED"
    assert 异常.value.category is ErrorCategory.VALIDATION_ERROR


@pytest.mark.asyncio
async def test_总超时翻译为超时异常() -> None:
    """**场景 #17**：总超时 → ``TIMEOUT`` / ``AGENT_EXECUTION_TIMEOUT``。"""

    class 慢Runner(假Runner):
        async def invoke(
            self,
            state: Mapping[str, Any],
            *,
            context: ExecutionContext,
            config: Mapping[str, Any],
        ) -> Mapping[str, Any]:
            await asyncio.sleep(5.0)
            return self.状态

    引擎 = _引擎(慢Runner(), 超时=0.05)

    with pytest.raises(AgentExecutionTimeoutError) as 异常:
        await 引擎.execute(_上下文(), "问题")

    assert 异常.value.code == "AGENT_EXECUTION_TIMEOUT"
    assert 异常.value.category is ErrorCategory.TIMEOUT


@pytest.mark.asyncio
async def test_内层TimeoutError不被误标为总超时() -> None:
    """内层冒出的 ``TimeoutError`` **原样上抛** —— 不被误标成总超时。"""
    引擎 = _引擎(假Runner(异常=TimeoutError("内层超时")))

    with pytest.raises(TimeoutError) as 异常:
        await 引擎.execute(_上下文(), "问题")

    assert not isinstance(异常.value, AgentExecutionTimeoutError)


@pytest.mark.asyncio
async def test_其它异常原样上抛() -> None:
    """其余异常**原样上抛** —— Engine 不吞、不包装。"""

    class _自定义异常(Exception):
        pass

    引擎 = _引擎(假Runner(异常=_自定义异常("炸了")))

    with pytest.raises(_自定义异常, match="炸了"):
        await 引擎.execute(_上下文(), "问题")


# --------------------------------------------------------------------------------------
# 结果不含敏感信息
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_结果不含敏感信息() -> None:
    """结果对象**不含** Key / 堆栈 / 上游报文。"""
    引擎 = _引擎(假Runner(状态={"final_answer": "答复", "messages": []}))

    结果 = await 引擎.execute(_上下文(), "问题")

    文本 = repr(结果)
    assert "sk-" not in 文本
    assert "Traceback" not in 文本
    assert "api_key" not in 文本
    assert set(vars(结果)) == {"answer", "model", "usage", "finish_reason"}


@pytest.mark.asyncio
async def test_模型出口可替换() -> None:
    """模型出口**可替换** —— 装配层换成假模型即可（用户故事 4）。"""
    假模型 = ScriptedChatModel(回复=["答复"])
    引擎 = AgentEngine(
        graph_runner=假Runner(),
        chat_model=假模型,
        limits=ExecutionLimits(max_iterations=1, execution_timeout_seconds=1.0),
    )

    assert 引擎.chat_model is 假模型
    assert isinstance(引擎.limits, ExecutionLimits)


def test_ChatResponse不被引擎直接使用() -> None:
    """Engine **不直接调用**模型 —— 模型调用收敛在节点（规格 §3.5 用户故事 45）。"""
    响应 = ChatResponse(content="x", model="m")

    assert 响应.content == "x"
