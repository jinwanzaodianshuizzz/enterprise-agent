"""请求上下文的端到端 HTTP 契约验收
（Phase 0.5E-01 · EA-05E01-T06 · Issue #44）。

以**进程内 ASGI 调用**（``tests/_support/asgi.py``）为唯一接缝，从 HTTP 入口
一路观察**响应头、响应体与日志输出**，把规格的跨切面场景固化成回归测试。

**与单元测试的分工**：各模块的单元级用例已随 T01~T05 交付
（``tests/unit/test_request_context.py`` / ``test_error_handling.py`` /
``test_logging_setup.py`` / ``test_architecture_imports.py``）——
本文件**不重复**单元层断言，只验证「装配后的应用对外表现出的契约」。

**不 mock 任何东西**：中间件、日志系统、错误边界全部走真实实现；
不起真实端口（进程内 ASGI 调用已足够），不引入 ``fastapi.testclient``
（与本仓库锁定的 ``httpx`` 家族分叉）。

**测试专用路由**：本文件注册了三个**仅存在于测试应用**的路由 ——
读取请求上下文、抛出未预期异常、触发请求体校验。它们用来观察「服务端
到底读到了什么」与「异常 / 校验失败在链路上如何表现」；
**生产代码不因此增加任何测试钩子**。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI, Request
from pydantic import BaseModel

from enterprise_agent.application.api.app import create_app
from enterprise_agent.infrastructure.logging.request_id import RequestIdFilter
from enterprise_agent.infrastructure.logging.setup import JsonFormatter
from enterprise_agent.shared.request_context import current_request_context

from ..._support.asgi import asgi_client
from ...settings import build_app_settings

pytestmark = [pytest.mark.integration, pytest.mark.contract]

#: 合规的请求 ID 形态 —— 32 位小写十六进制（UUIDv7 的 ``.hex``）。
请求ID正则 = re.compile(r"^[0-9a-f]{32}$")

#: 校验失败用例的**用户输入哨兵** —— 断言它**绝不**出现在日志里。
口令哨兵 = "口令-SENTINEL-9f3a"


# --------------------------------------------------------------------------------------
# 测试专用路由（只存在于测试应用）
# --------------------------------------------------------------------------------------


class _校验体(BaseModel):
    """校验失败用例的请求体模型。"""

    数量: int


async def _读上下文(request: Request) -> dict[str, Any]:
    """回显**服务端读到的**请求上下文。

    同时回显 ``scope["state"]`` 里的 ``request_id`` —— 两条读取路径必须
    **同源同值**（规格 D8）。
    """
    上下文 = current_request_context()
    状态 = request.scope.get("state") or {}
    return {
        "上下文": (
            {
                "request_id": 上下文.request_id,
                "method": 上下文.method,
                "path": 上下文.path,
                "client_host": 上下文.client_host,
            }
            if 上下文 is not None
            else None
        ),
        "state_request_id": 状态.get("request_id"),
    }


async def _抛未预期异常() -> None:
    """抛出未预期异常 —— 观察错误边界的产出与「照旧上抛」语义。"""
    raise RuntimeError("测试用未预期异常")


async def _校验(体: _校验体) -> dict[str, Any]:
    """请求体校验端点 —— 传错类型即触发 ``RequestValidationError``。"""
    return {"数量": 体.数量}


# --------------------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------------------


@pytest.fixture
def 契约应用() -> FastAPI:
    """装配好的应用实例（含测试专用路由）。

    **每个用例一份实例**：测试路由会改变应用的状态，共享会话级实例会
    让用例之间互相影响。
    """
    应用 = create_app(build_app_settings())
    应用.add_api_route("/测试/上下文", _读上下文, methods=["GET"])
    应用.add_api_route("/测试/未预期异常", _抛未预期异常, methods=["GET"])
    应用.add_api_route("/测试/校验", _校验, methods=["POST"])
    return 应用


@pytest.fixture
def 日志捕获() -> Iterator[io.StringIO]:
    """捕获日志输出 —— **复刻生产环境根 Handler 的组合**。

    刻意用生产同款 :class:`JsonFormatter` + :class:`RequestIdFilter`：
    断言「``request_id`` 出现在 JSON **顶层键**」必须在**真实输出形态**上验，
    否则断言的只是内部实现细节。

    根记录器级别临时降到 ``DEBUG``（访问日志是 INFO 级），退出时还原。
    """
    缓冲 = io.StringIO()
    处理器 = logging.StreamHandler(缓冲)
    处理器.setFormatter(JsonFormatter())
    处理器.addFilter(RequestIdFilter())

    根 = logging.getLogger()
    原级别 = 根.level
    根.setLevel(logging.DEBUG)
    根.addHandler(处理器)
    try:
        yield 缓冲
    finally:
        根.removeHandler(处理器)
        根.setLevel(原级别)


def _解析日志(缓冲: io.StringIO) -> list[dict[str, Any]]:
    """把捕获到的日志解析成 JSON 记录列表。"""
    记录: list[dict[str, Any]] = []
    for 行 in 缓冲.getvalue().splitlines():
        if 行.strip():
            记录.append(json.loads(行))
    return 记录


# --------------------------------------------------------------------------------------
# T1 / T3 / T16 —— 无上游 ID 时生成合规 ID
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_T1_无上游ID时响应头带合规请求ID(契约应用: FastAPI) -> None:
    """T1：没有上游 ID 时，响应头 ``X-Request-ID`` 为 32 位小写十六进制。"""
    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.get("/health/live")

    请求ID = 响应.headers.get("x-request-id")
    assert 请求ID is not None, "响应头缺少 X-Request-ID"
    assert 请求ID正则.fullmatch(请求ID), f"请求 ID 形态不合规: {请求ID}"


@pytest.mark.asyncio
async def test_T3_缺失上游ID时生成新值(契约应用: FastAPI) -> None:
    """T3：上游 ID 缺失时生成新值，形态合法。"""
    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.get("/health/live")

    assert 请求ID正则.fullmatch(响应.headers["x-request-id"])


@pytest.mark.asyncio
async def test_T16_两次请求的ID不同(契约应用: FastAPI) -> None:
    """T16：两次请求的 ID **不同**，且都匹配既有正则与长度上限。"""
    async with asgi_client(契约应用) as 客户端:
        第一次 = await 客户端.get("/health/live")
        第二次 = await 客户端.get("/health/live")

    甲 = 第一次.headers["x-request-id"]
    乙 = 第二次.headers["x-request-id"]
    assert 甲 != 乙, "两次请求的 request_id 相同"
    for 值 in (甲, 乙):
        assert 请求ID正则.fullmatch(值)
        assert len(值) <= 64


# --------------------------------------------------------------------------------------
# T2 —— 合规上游 ID 被沿用
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_T2_合规上游ID被沿用(契约应用: FastAPI) -> None:
    """T2：上游传入合规 ID 时被原样沿用，响应头 == 上游值。"""
    上游 = "upstream-abc_123"

    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.get("/health/live", headers={"X-Request-ID": 上游})

    assert 响应.headers["x-request-id"] == 上游


# --------------------------------------------------------------------------------------
# T4 / T5 —— 非法 / 超长上游 ID 被替换，原值不出现
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_T4_非法上游ID被替换且原值不出现(
    契约应用: FastAPI, 日志捕获: io.StringIO
) -> None:
    """T4：非法 ID（含空格 / 换行 / 中文）被替换，原值不出现在任何出口。

    「含空格 / 换行 / 中文」三者的**字节**直接进 ASGI 作用域 ——
    真实 HTTP 服务器未必接受它们，但**客户端可控的原始字节**才是
    守卫要防的对象。
    """
    非法值 = [
        ("含空格", b"abc def"),
        ("含换行", b"abc\ndef"),
        ("含中文", "中文".encode()),
        # 首尾空白：**整体**非法，不裁剪后沿用（规格 D2 的字符集不含空白）
        ("首部空白", b" abc-def"),
        ("尾部空白", b"abc-def "),
        ("首尾空白", b" abc-def "),
        # 末尾换行 —— 正则若用 ``$`` 会被判为匹配（``$`` 允许匹配末尾换行之前）
        ("末尾换行", b"abc-def\n"),
    ]

    async with asgi_client(契约应用) as 客户端:
        for 名称, 原始 in 非法值:
            响应 = await 客户端.get(
                "/health/live", headers=[(b"x-request-id", 原始)]
            )

            请求ID = 响应.headers["x-request-id"]
            assert 请求ID正则.fullmatch(请求ID), f"{名称} 未被替换: {请求ID}"
            assert 原始.decode("utf-8", errors="ignore") not in 响应.text
            assert 原始.decode("utf-8", errors="ignore") not in str(响应.headers)

    assert 非法值[0][1].decode() not in 日志捕获.getvalue()


@pytest.mark.asyncio
async def test_T5_超长上游ID被替换且原值不出现(
    契约应用: FastAPI, 日志捕获: io.StringIO
) -> None:
    """T5：超过长度上限（64）的 ID 被替换，原值不出现在任何出口。"""
    超长 = "a" * 200

    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.get("/health/live", headers={"X-Request-ID": 超长})

    请求ID = 响应.headers["x-request-id"]
    assert 请求ID正则.fullmatch(请求ID), "超长 ID 未被替换"
    assert 超长 not in 响应.text
    assert 超长 not in str(响应.headers)
    assert 超长 not in 日志捕获.getvalue()


# --------------------------------------------------------------------------------------
# T6 —— 响应头回写与 CORS 暴露
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_T6_错误信封与响应头同源(契约应用: FastAPI) -> None:
    """T6：响应头 ID 与错误信封里的 ``request_id`` **一致**。"""
    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.get("/不存在的路径")

    assert 响应.status_code == 404
    assert 响应.json()["error"]["request_id"] == 响应.headers["x-request-id"]


@pytest.mark.asyncio
async def test_T6_CORS暴露请求ID响应头(契约应用: FastAPI) -> None:
    """T6：CORS 的 ``expose_headers`` 含 ``X-Request-ID``。

    少了这一条，浏览器端**读不到**该响应头 —— 前端就失去了串联点。
    """
    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.get(
            "/health/live", headers={"Origin": "http://localhost:5173"}
        )

    暴露 = 响应.headers.get("access-control-expose-headers", "")
    assert "X-Request-ID" in 暴露


# --------------------------------------------------------------------------------------
# T7 / T8 —— 未预期异常
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_T7_未预期异常产出统一信封(契约应用: FastAPI) -> None:
    """T7：未预期异常返回 500 统一信封，信封含 ``request_id``。"""
    async with asgi_client(契约应用, raise_app_exceptions=False) as 客户端:
        响应 = await 客户端.get("/测试/未预期异常")

    assert 响应.status_code == 500
    信封 = 响应.json()["error"]
    assert 信封["request_id"] == 响应.headers["x-request-id"]
    assert 信封["category"] == "INTERNAL_ERROR"


@pytest.mark.asyncio
async def test_T7_异常照旧上抛(契约应用: FastAPI) -> None:
    """T7：异常**照旧上抛**（ADR-0021 D5 不变）。

    错误边界产出 500 响应后仍把异常抛给上层 —— 服务器会记录它，
    测试客户端的 ``raise_app_exceptions=True`` 语义也保持不变。
    """
    async with asgi_client(契约应用) as 客户端:
        with pytest.raises(RuntimeError, match="测试用未预期异常"):
            await 客户端.get("/测试/未预期异常")


@pytest.mark.asyncio
async def test_T7_同一异常只记录一条(
    契约应用: FastAPI, 日志捕获: io.StringIO
) -> None:
    """T7：同一次未预期异常**只产生一条**带堆栈的日志记录。

    进程内 ASGI 调用**不经过** uvicorn 的 ``run_asgi`` —— 这里断言的是
    「应用层只记一条」；「uvicorn 那条重复记录被丢弃」由单元层的
    ``AlreadyLoggedExceptionFilter`` 用例覆盖。
    """
    async with asgi_client(契约应用, raise_app_exceptions=False) as 客户端:
        await 客户端.get("/测试/未预期异常")

    异常记录 = [
        记录
        for 记录 in _解析日志(日志捕获)
        if "未处理异常" in 记录.get("message", "")
    ]
    assert len(异常记录) == 1, f"异常记录条数异常: {len(异常记录)}"
    assert "exception" in 异常记录[0], "异常记录必须带堆栈"


@pytest.mark.asyncio
async def test_T8_异常日志带请求ID字段且与响应头一致(
    契约应用: FastAPI, 日志捕获: io.StringIO
) -> None:
    """T8：异常日志的 ``request_id`` 是 JSON **顶层键**，且与响应头一致。"""
    async with asgi_client(契约应用, raise_app_exceptions=False) as 客户端:
        响应 = await 客户端.get("/测试/未预期异常")

    异常记录 = [
        记录
        for 记录 in _解析日志(日志捕获)
        if "未处理异常" in 记录.get("message", "")
    ]
    assert len(异常记录) == 1
    assert 异常记录[0]["request_id"] == 响应.headers["x-request-id"]


# --------------------------------------------------------------------------------------
# T9 —— 并发上下文隔离
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_T9_并发请求上下文互不串扰(契约应用: FastAPI) -> None:
    """T9：并发发起 N 个请求，各自带各自的 ID，服务端读到的**不串号**。

    断言的是**服务端读到的上下文**（``/测试/上下文`` 回显），而不只是
    响应头 —— 响应头由中间件直接回写，读到上下文才是真正的隔离证据。
    """
    数量 = 8
    期望 = [f"concurrent-{序:02d}" for 序 in range(数量)]

    async with asgi_client(契约应用) as 客户端:
        响应们 = await asyncio.gather(
            *(
                客户端.get("/测试/上下文", headers={"X-Request-ID": 标识})
                for 标识 in 期望
            )
        )

    for 响应, 标识 in zip(响应们, 期望, strict=True):
        主体 = 响应.json()
        assert 响应.headers["x-request-id"] == 标识
        assert 主体["上下文"]["request_id"] == 标识, "服务端读到了别的请求的 ID"
        assert 主体["state_request_id"] == 标识, "scope 状态里的 ID 串号了"


# --------------------------------------------------------------------------------------
# T10 —— 请求结束后的上下文清理
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_T10_请求结束后上下文被清理(契约应用: FastAPI) -> None:
    """T10：请求完成后，调用方读到「无上下文」。"""
    async with asgi_client(契约应用) as 客户端:
        await 客户端.get("/health/live")

    assert current_request_context() is None


# --------------------------------------------------------------------------------------
# T11 —— Health 路由兼容性
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_T11_探针路由行为不变且仍带请求头(契约应用: FastAPI) -> None:
    """T11：四个探针路径都正常返回，且**仍带请求头**。

    部署侧的探针配置无需调整 —— 上下文机制不得影响探针。

    **状态码口径（Phase 0.7-01）**：存活探针恒 200；就绪探针在**未进入
    lifespan** 时为 503（阶段 ``INITIALIZING`` → 不就绪）。断言按
    「存活 200 / 就绪 503」分别写，不笼统断言「都是 200」。
    """
    async with asgi_client(契约应用) as 客户端:
        for 路径 in ("/health/live", "/healthz"):
            响应 = await 客户端.get(路径)

            assert 响应.status_code == 200, f"{路径} 状态码异常"
            assert 请求ID正则.fullmatch(响应.headers.get("x-request-id", ""))

        for 路径 in ("/health/ready", "/readyz"):
            响应 = await 客户端.get(路径)

            assert 响应.status_code == 503, f"{路径} 状态码异常"
            assert 请求ID正则.fullmatch(响应.headers.get("x-request-id", ""))


# --------------------------------------------------------------------------------------
# A4 —— 上下文承载内容
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_A4_上下文只承载四项且路径不含查询串(契约应用: FastAPI) -> None:
    """A4：上下文恰为四项；``path`` **不含** query string。

    query string 常含 token —— 放进上下文等于把敏感值复制进日志路径。
    """
    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.get("/测试/上下文?token=敏感值-SECRET")

    上下文 = 响应.json()["上下文"]
    assert set(上下文) == {"request_id", "method", "path", "client_host"}
    assert 上下文["method"] == "GET"
    assert 上下文["path"] == "/测试/上下文"
    assert "token" not in 上下文["path"]
    assert 上下文["client_host"] == "127.0.0.1"


# --------------------------------------------------------------------------------------
# T15 —— 校验失败脱敏
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_T15_校验失败日志不含用户输入原值(
    契约应用: FastAPI, 日志捕获: io.StringIO
) -> None:
    """T15：校验失败的日志**不含**用户提交的原始值（含口令字样）。"""
    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.post("/测试/校验", json={"数量": 口令哨兵})

    assert 响应.status_code == 422
    assert 口令哨兵 not in 日志捕获.getvalue(), "用户输入原值进了日志"


@pytest.mark.asyncio
async def test_T15_校验明细与日志同源同口径(
    契约应用: FastAPI, 日志捕获: io.StringIO
) -> None:
    """T15：日志明细含 ``field`` / ``type`` / ``message``，与响应明细同源。"""
    async with asgi_client(契约应用) as 客户端:
        响应 = await 客户端.post("/测试/校验", json={"数量": 口令哨兵})

    字段明细 = 响应.json()["error"]["details"]["fields"]
    assert len(字段明细) == 1
    # FastAPI 的校验位置带来源前缀（``body.``）—— 断言到字段名即可。
    assert 字段明细[0]["field"].endswith("数量")
    assert 字段明细[0]["type"]
    assert 字段明细[0]["message"]

    日志文本 = 日志捕获.getvalue()
    assert "数量" in 日志文本, "日志缺少字段级明细"
    assert 字段明细[0]["type"] in 日志文本, "日志明细与响应明细不同源"
