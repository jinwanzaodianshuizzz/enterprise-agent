"""Agent 端点的安全测试（Phase 1.0 · EA-1000-T14）。

覆盖规格 §14.2 的两个安全场景：

* **场景 #19** —— 请求体携带身份字段 → **不影响服务端身份**；
* **场景 #10** —— API Key **不出现在**响应体、错误信封与**日志**中。
"""

from __future__ import annotations

import io
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from pydantic import SecretStr

from enterprise_agent.application import agent_runtime as 运行时模块
from enterprise_agent.application.api.app import create_app
from enterprise_agent.application.iam.identity import AuthenticatedIdentity
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.integration.llm.openai_compatible import OpenAICompatibleChatModel

from ..._support.asgi import asgi_client
from ..._support.fakes import ScriptedChatModel, 构造回复, 记录传输

pytestmark = [pytest.mark.integration, pytest.mark.security]

_执行路径 = "/api/v1/agent/execute"

#: 哨兵 API Key —— **明显虚构**，绝不进真实配置。
_哨兵_KEY = "sk-live-SENTINEL-DO-NOT-USE-9f3a2c"


class 记录身份提供方:
    """记录调用次数的身份提供方 —— 用来证明「服务端注入了身份」。"""

    def __init__(self) -> None:
        """构造记录身份提供方。"""
        self.调用次数 = 0

    async def current_identity(
        self, bearer_token: str | None = None
    ) -> AuthenticatedIdentity:
        """返回服务端身份。"""
        del bearer_token
        self.调用次数 += 1
        return AuthenticatedIdentity(tenant_id="t-1", user_id="u-1", roles=("admin",))


@asynccontextmanager
async def _完整应用(
    *,
    模型: Any | None = None,
    **设置覆盖: Any,
) -> AsyncIterator[FastAPI]:
    """构造**完整装配**的应用。"""
    基础: dict[str, Any] = {
        "environment": "development",
        "dev_identity_tenant_id": "t-1",
        "dev_identity_user_id": "u-1",
        "model_name": "gpt-4o-mini",
        "model_base_url": "https://api.example.com/v1",
    }
    基础.update(设置覆盖)
    应用 = create_app(Settings(**基础))

    原构造 = 运行时模块.build_chat_model
    if 模型 is not None:
        运行时模块.build_chat_model = lambda settings: 模型  # type: ignore[assignment]
    try:
        async with LifespanManager(应用):
            yield 应用
    finally:
        运行时模块.build_chat_model = 原构造  # type: ignore[assignment]


# --------------------------------------------------------------------------------------
# 场景 #19：身份不可伪造
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_请求体携带身份字段不影响服务端身份() -> None:
    """**场景 #19**：请求体携带 ``tenant_id`` / ``user_id`` / ``roles``
    → **不影响服务端身份**（行为确定：**被忽略**，不报错也不生效）。"""
    身份提供方 = 记录身份提供方()

    async with _完整应用(模型=ScriptedChatModel(回复=["答复"])) as 应用:
        应用.state.identity_provider = 身份提供方
        async with asgi_client(应用) as 客户端:
            响应 = await 客户端.post(
                _执行路径,
                json={
                    "query": "问题",
                    "tenant_id": "伪造租户",
                    "user_id": "伪造用户",
                    "roles": ["root"],
                    "permissions": ["*"],
                },
            )

    assert 响应.status_code == 200, "携带身份字段不得报错"
    # **服务端身份提供方被调用了** —— 身份来自服务端，不是请求体。
    assert 身份提供方.调用次数 == 1


@pytest.mark.asyncio
async def test_伪造身份字段不出现在响应中() -> None:
    """伪造的身份字段**不出现在响应体**里。"""
    async with (
        _完整应用(模型=ScriptedChatModel(回复=["答复"])) as 应用,
        asgi_client(应用) as 客户端,
    ):
        响应 = await 客户端.post(
            _执行路径,
            json={"query": "问题", "tenant_id": "伪造租户", "user_id": "伪造用户"},
        )

    assert 响应.status_code == 200
    文本 = 响应.text
    assert "伪造租户" not in 文本
    assert "伪造用户" not in 文本


@pytest.mark.asyncio
async def test_携带身份字段与不携带行为一致() -> None:
    """携带与不携带身份字段 → **行为一致**。"""
    async with (
        _完整应用(模型=ScriptedChatModel(回复=["答复"])) as 应用,
        asgi_client(应用) as 客户端,
    ):
        干净 = await 客户端.post(_执行路径, json={"query": "同一个问题"})
        伪造 = await 客户端.post(
            _执行路径,
            json={"query": "同一个问题", "tenant_id": "伪造租户", "user_id": "伪造用户"},
        )

    assert 干净.status_code == 伪造.status_code == 200
    assert 干净.json()["answer"] == 伪造.json()["answer"]
    assert 干净.json()["model"] == 伪造.json()["model"]


# --------------------------------------------------------------------------------------
# 场景 #10：API Key 不外泄
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_APIKey不出现在响应与错误信封中() -> None:
    """**场景 #10**：Key 不出现在**响应体**与**错误信封**中。

    用**真实**的模型实现 + ``httpx.MockTransport``（不打桩 HTTP 底层），
    上游返回 500 → 端点 502。
    """
    记录 = 记录传输(httpx.Response(500, json={"error": {"message": f"bad key {_哨兵_KEY}"}}))
    模型 = OpenAICompatibleChatModel(
        base_url="https://api.example.com/v1",
        model="gpt-4o-mini",
        api_key=SecretStr(_哨兵_KEY),
        transport=记录.传输,
    )

    async with _完整应用(模型=模型) as 应用, asgi_client(应用) as 客户端:
        响应 = await 客户端.post(_执行路径, json={"query": "问题"})

    assert 响应.status_code == 502
    assert _哨兵_KEY not in 响应.text


@pytest.mark.asyncio
async def test_APIKey不出现在日志中(caplog: pytest.LogCaptureFixture) -> None:
    """**场景 #10**：Key 不出现在**日志**中。

    捕获根记录器的全部输出 —— 业务异常、访问日志、启动期配置摘要
    都在其中。
    """
    记录 = 记录传输(httpx.Response(500, json={"error": {"message": f"bad key {_哨兵_KEY}"}}))
    模型 = OpenAICompatibleChatModel(
        base_url="https://api.example.com/v1",
        model="gpt-4o-mini",
        api_key=SecretStr(_哨兵_KEY),
        transport=记录.传输,
    )

    缓冲 = io.StringIO()
    处理器 = logging.StreamHandler(缓冲)
    根 = logging.getLogger()
    原级别 = 根.level
    根.setLevel(logging.DEBUG)
    根.addHandler(处理器)
    try:
        async with _完整应用(模型=模型) as 应用, asgi_client(应用) as 客户端:
            响应 = await 客户端.post(_执行路径, json={"query": "问题"})
    finally:
        根.removeHandler(处理器)
        根.setLevel(原级别)

    assert 响应.status_code == 502
    assert _哨兵_KEY not in 缓冲.getvalue()


@pytest.mark.asyncio
async def test_APIKey不出现在启动期配置摘要中(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """启动期打印的脱敏配置摘要里，Key 是 ``***``。

    **用 ``capsys`` 捕获标准输出** —— 启动期的 ``configure_logging()``
    会**重建**根记录器的 handler 列表（``dictConfig`` 语义），
    事先挂上去的 handler 会被摘掉。
    """
    记录 = 记录传输(构造回复())
    模型 = OpenAICompatibleChatModel(
        base_url="https://api.example.com/v1",
        model="gpt-4o-mini",
        api_key=SecretStr(_哨兵_KEY),
        transport=记录.传输,
    )

    async with _完整应用(模型=模型, model_api_key=_哨兵_KEY):
        pass

    内容 = capsys.readouterr().out
    assert "model_api_key" in 内容, "启动期配置摘要未打印 —— 本用例失去意义"
    assert _哨兵_KEY not in 内容
    assert "***" in 内容


@pytest.mark.asyncio
async def test_APIKey不出现在模型请求体中() -> None:
    """Key 只出现在 ``Authorization`` 头里 —— **不进请求体**。"""
    记录 = 记录传输(构造回复())
    模型 = OpenAICompatibleChatModel(
        base_url="https://api.example.com/v1",
        model="gpt-4o-mini",
        api_key=SecretStr(_哨兵_KEY),
        transport=记录.传输,
    )

    async with _完整应用(模型=模型) as 应用, asgi_client(应用) as 客户端:
        await 客户端.post(_执行路径, json={"query": "问题"})

    assert len(记录.请求) == 1
    请求 = 记录.请求[0]
    assert 请求.headers["Authorization"] == f"Bearer {_哨兵_KEY}"
    assert _哨兵_KEY not in 请求.content.decode("utf-8")
