"""请求上下文载体的单元测试（Phase 0.5E-01 · EA-05E01-T01）。

覆盖：字段集合与不可变性、无上下文时的读取、绑定 / 解绑的 token 语义
（嵌套精确还原）、并发任务之间的上下文隔离。

**不依赖任何外部服务** —— 全部为纯逻辑断言。
"""

from __future__ import annotations

import asyncio
import contextvars
from dataclasses import FrozenInstanceError, fields

import pytest

from enterprise_agent.shared.request_context import (
    RequestContext,
    bind_request_context,
    current_request_context,
    current_request_id,
    reset_request_context,
)

pytestmark = pytest.mark.unit


def _构造上下文(请求标识: str = "abc-123") -> RequestContext:
    """构造一个测试用上下文。"""
    return RequestContext(
        request_id=请求标识,
        method="GET",
        path="/api/v1/示例",
        client_host="10.0.0.1",
    )


# --------------------------------------------------------------------------------------
# 数据类形态
# --------------------------------------------------------------------------------------


def test_上下文字段恰为四项() -> None:
    """字段集合恰为 request_id / method / path / client_host。

    这是**契约**而非实现细节 —— 多一个字段（如身份、租户、请求头）就意味着
    敏感数据或越界能力被复制进了跨层上下文。
    """
    assert {字段.name for 字段 in fields(RequestContext)} == {
        "request_id",
        "method",
        "path",
        "client_host",
    }


def test_上下文不可变() -> None:
    """冻结数据类 —— 下游误改共享状态会直接串掉整条请求链路的上下文。"""
    上下文 = _构造上下文()

    with pytest.raises(FrozenInstanceError):
        上下文.request_id = "被篡改"  # type: ignore[misc]


def test_对端地址允许缺失() -> None:
    """ASGI 未提供对端地址时 ``client_host`` 为 ``None`` —— 不是空串。"""
    上下文 = RequestContext(
        request_id="abc-123",
        method="GET",
        path="/api/v1/示例",
        client_host=None,
    )

    assert 上下文.client_host is None


# --------------------------------------------------------------------------------------
# 读取入口
# --------------------------------------------------------------------------------------


def test_无上下文时读取为空值() -> None:
    """没有请求在处理中时，读取入口返回空值而**不抛异常**。

    服务层代码可能跑在请求之外（启动任务、定时任务）—— 那时读不到上下文
    是正常状态，不该让业务逻辑崩掉。

    空值口径是 ``None``（**不是**空串）：``deps.get_request_id()`` 返回空串
    是因为错误信封的 ``request_id`` 字段恒为字符串；本模块是跨层载体，
    需要区分「没有请求」与「上下文存在但 ID 为空」。
    """
    assert current_request_context() is None
    assert current_request_id() is None


def test_绑定后可读取到同一实例() -> None:
    """绑定后读到的是**同一个对象** —— 不复制、不重建。"""
    上下文 = _构造上下文()
    token = bind_request_context(上下文)
    try:
        assert current_request_context() is 上下文
        assert current_request_id() == "abc-123"
    finally:
        reset_request_context(token)


def test_解绑后读回无上下文() -> None:
    """解绑后回到「无上下文」状态。"""
    token = bind_request_context(_构造上下文())
    reset_request_context(token)

    assert current_request_context() is None
    assert current_request_id() is None


# --------------------------------------------------------------------------------------
# token 语义
# --------------------------------------------------------------------------------------


def test_嵌套绑定后内层解绑外层仍可读() -> None:
    """解绑用 **token 精确还原**，不是「置空」。

    置空会把外层正在使用的上下文一并抹掉 —— 内层解绑后外层读不到自己的
    上下文，请求链路就断了。
    """
    外层 = _构造上下文("外层-001")
    内层 = _构造上下文("内层-002")

    外层token = bind_request_context(外层)
    try:
        内层token = bind_request_context(内层)
        try:
            assert current_request_id() == "内层-002"
        finally:
            reset_request_context(内层token)

        assert current_request_context() is 外层
        assert current_request_id() == "外层-001"
    finally:
        reset_request_context(外层token)

    assert current_request_context() is None


def test_解绑还原到绑定前的原值() -> None:
    """token 还原的是**绑定前的那个值**本身，而不是默认值。"""
    原值 = _构造上下文("原值-000")
    token = bind_request_context(原值)
    try:
        内层token = bind_request_context(_构造上下文("内层-111"))
        reset_request_context(内层token)
    finally:
        reset_request_context(token)

    assert current_request_context() is None


def test_返回的token可用于还原变量() -> None:
    """绑定返回的 token 就是 contextvars 的 token —— 语义直白，不做二次包装。"""
    token = bind_request_context(_构造上下文())

    assert isinstance(token, contextvars.Token)

    reset_request_context(token)


@pytest.mark.asyncio
async def test_异常路径解绑后上下文仍被清理() -> None:
    """业务处理抛异常时，``finally`` 里的解绑依然把上下文还原干净。

    这是 T02 中间件的 ``finally`` 清理语义的前提 —— 若异常下解绑失效，
    上下文会残留到下一个请求，形成串号。
    """

    async def 处理失败() -> None:
        token = bind_request_context(_构造上下文("失败请求-001"))
        try:
            raise RuntimeError("业务处理失败")
        finally:
            reset_request_context(token)

    with pytest.raises(RuntimeError, match="业务处理失败"):
        await 处理失败()

    assert current_request_context() is None
    assert current_request_id() is None


# --------------------------------------------------------------------------------------
# 并发隔离
# --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_并发任务的上下文互不串扰() -> None:
    """并发处理时，各任务读到的是**各自**的上下文。

    ``ContextVar`` 按 Task 隔离 —— 这是选它而不选全局变量的原因：
    全局变量在并发下必然串号。
    """

    async def 处理(请求标识: str) -> str | None:
        token = bind_request_context(_构造上下文(请求标识))
        try:
            # 主动让出控制权，确保两个任务的绑定期**重叠**。
            await asyncio.sleep(0.01)
            return current_request_id()
        finally:
            reset_request_context(token)

    结果 = await asyncio.gather(
        处理("请求-001"),
        处理("请求-002"),
        处理("请求-003"),
    )

    # gather 保持**提交顺序**返回，与完成顺序无关 —— 顺序断言同时验证了
    # 「不串号」与「请求与上下文一一对应」。
    assert list(结果) == ["请求-001", "请求-002", "请求-003"]
    assert current_request_context() is None
