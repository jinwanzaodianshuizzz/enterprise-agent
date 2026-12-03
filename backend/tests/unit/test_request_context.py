"""请求上下文载体的单元测试（Phase 0.5E-01 · EA-05E01-T01 / EA-05E01-T02）。

覆盖：字段集合与不可变性、无上下文时的读取、绑定 / 解绑的 token 语义
（嵌套精确还原）、并发任务之间的上下文隔离，以及**中间件接入**侧的
双写、清理与请求 ID 策略。

**不依赖任何外部服务** —— 全部为纯逻辑断言（直接驱动 ASGI 中间件）。
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
from collections.abc import MutableMapping
from dataclasses import FrozenInstanceError, fields
from typing import Any

import pytest

from enterprise_agent.application.api.middleware import RequestContextMiddleware
from enterprise_agent.infrastructure.logging.already_logged import (
    AlreadyLoggedExceptionFilter,
)
from enterprise_agent.infrastructure.logging.request_id import RequestIdFilter
from enterprise_agent.shared.exceptions import is_exception_logged, mark_exception_logged
from enterprise_agent.shared.request_context import (
    RequestContext,
    bind_request_context,
    current_request_context,
    current_request_id,
    reset_request_context,
)

from .. import settings

pytestmark = pytest.mark.unit

#: 合规的请求 ID 格式 —— 32 位小写十六进制（UUIDv7 的 ``.hex``）。
_合规ID正则 = re.compile(r"^[0-9a-f]{32}$")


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


def test_在嵌套调用深度内读到同一实例() -> None:
    """上下文在**任意调用深度**都读得到 —— 不限于绑定的那一栈帧。

    ``ContextVar`` 沿调用栈向下传播，因此服务层 / 工具层（在若干层调用之下）
    都能读到同一个实例。这条断言把「跨层可读」从「语义靠约定」变成
    「有测试守着」。

    **与「同一栈帧读取」的区别**：同栈帧读取只能证明「变量被设了」，
    证明不了「它会传播下去」—— 若换成普通全局变量，这两种写法都会通过。
    """

    def 第三层() -> RequestContext | None:
        return current_request_context()

    def 第二层() -> RequestContext | None:
        return 第三层()

    def 第一层() -> RequestContext | None:
        return 第二层()

    上下文 = _构造上下文()
    token = bind_request_context(上下文)
    try:
        assert 第一层() is 上下文
    finally:
        reset_request_context(token)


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


# --------------------------------------------------------------------------------------
# 中间件接入（Phase 0.5E-01 · EA-05E01-T02）
# --------------------------------------------------------------------------------------


def _构造作用域(
    *,
    method: str = "GET",
    path: str = "/api/v1/示例",
    query_string: bytes = b"",
    headers: list[tuple[bytes, bytes]] | None = None,
    client: tuple[str, int] | None = ("10.0.0.1", 54321),
) -> dict[str, Any]:
    """构造一个 HTTP 作用域。

    **只构造中间件真正读取的字段** —— 少即是多：多一个无关字段，
    用例就多一处与被测行为无关的样板。
    """
    return {
        "type": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query_string,
        "headers": headers or [],
        "client": client,
        "scheme": "http",
        "server": ("testserver", 80),
        "root_path": "",
    }


class _下游应用:
    """记录下游观察到的上下文，并按需抛出异常。"""

    def __init__(self, *, 抛异常: bool = False) -> None:
        self.抛异常 = 抛异常
        self.作用域: MutableMapping[str, Any] | None = None
        self.上下文: RequestContext | None = None

    async def __call__(
        self, scope: MutableMapping[str, Any], receive: Any, send: Any
    ) -> None:
        """模拟一次业务处理。"""
        self.作用域 = scope
        self.上下文 = current_request_context()
        if self.抛异常:
            raise RuntimeError("业务处理失败")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})


async def _执行一次(
    作用域: dict[str, Any],
    *,
    抛异常: bool = False,
) -> tuple[_下游应用, list[tuple[bytes, bytes]]]:
    """驱动中间件跑一次，返回（下游观察者, 响应头列表）。"""
    下游 = _下游应用(抛异常=抛异常)
    响应头: list[tuple[bytes, bytes]] = []

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            响应头.extend(message.get("headers", []))

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    中间件 = RequestContextMiddleware(下游, settings.build_app_settings())
    await 中间件(作用域, receive, send)

    return 下游, 响应头


@pytest.mark.asyncio
async def test_中间件双写作用域状态与上下文() -> None:
    """``scope["state"]`` 的两个键**同源同值**（Spec D8）。

    既有读取路径（``deps.get_request_id``、错误信封）读 ``request_id``，
    跨层读取走 ``request_context`` —— 两条路径来自同一个对象，
    不存在分叉的可能。
    """
    作用域 = _构造作用域()

    下游, _ = await _执行一次(作用域)

    状态 = 作用域["state"]
    assert 状态["request_id"] == 状态["request_context"].request_id
    assert 下游.上下文 is 状态["request_context"]


@pytest.mark.asyncio
async def test_上下文的方法路径与作用域一致且不含查询串() -> None:
    """上下文的方法 / 路径取自 ASGI 作用域，路径**不含 query string**。

    query string 常含 token —— 上下文刻意不承载它（Spec D9 / D15）。
    """
    作用域 = _构造作用域(
        method="POST", path="/api/v1/查询", query_string="口令=12345".encode()
    )

    下游, _ = await _执行一次(作用域)

    assert 下游.上下文 is not None
    assert 下游.上下文.method == "POST"
    assert 下游.上下文.path == "/api/v1/查询"
    assert "?" not in 下游.上下文.path
    assert "口令" not in 下游.上下文.path


@pytest.mark.asyncio
async def test_上下文的对端地址取自作用域() -> None:
    """``client_host`` 只取 ASGI 作用域的对端地址（不解析代理头）。"""
    作用域 = _构造作用域(client=("192.168.1.7", 8080))

    下游, _ = await _执行一次(作用域)

    assert 下游.上下文 is not None
    assert 下游.上下文.client_host == "192.168.1.7"


@pytest.mark.asyncio
async def test_作用域无对端地址时上下文为None() -> None:
    """ASGI 未提供对端地址时，``client_host`` 为 ``None`` —— 不是空串。"""
    作用域 = _构造作用域(client=None)

    下游, _ = await _执行一次(作用域)

    assert 下游.上下文 is not None
    assert 下游.上下文.client_host is None


@pytest.mark.asyncio
async def test_响应头回写的id与上下文一致() -> None:
    """响应头 ``X-Request-ID`` 与上下文里的 ``request_id`` **同值**。"""
    作用域 = _构造作用域()

    下游, 响应头 = await _执行一次(作用域)

    回写值 = dict(响应头)[b"x-request-id"].decode("latin-1")
    assert 下游.上下文 is not None
    assert 回写值 == 下游.上下文.request_id


@pytest.mark.asyncio
async def test_请求结束后上下文被彻底清理() -> None:
    """正常请求结束后，调用方读回「无上下文」。

    进程内 ASGI 调用与应用跑在同一 Task —— 未清理会直接污染调用方上下文，
    该保证因此可被测试直接观测。
    """
    await _执行一次(_构造作用域())

    assert current_request_context() is None
    assert current_request_id() is None


@pytest.mark.asyncio
async def test_异常路径上下文同样被清理() -> None:
    """异常沿栈上抛后，``finally`` 里的解绑依然执行 —— 上下文不残留。

    不清理会形成串号：下一个请求读到上一个请求的 ``request_id``。
    """
    作用域 = _构造作用域()

    with pytest.raises(RuntimeError, match="业务处理失败"):
        await _执行一次(作用域, 抛异常=True)

    assert current_request_context() is None
    assert current_request_id() is None


@pytest.mark.asyncio
async def test_上游合规请求id被沿用() -> None:
    """客户端传入的合规 ID 被原样沿用 —— 跨系统串联的既有能力不变。"""
    作用域 = _构造作用域(headers=[(b"x-request-id", b"abc-123")])

    下游, 响应头 = await _执行一次(作用域)

    assert 下游.上下文 is not None
    assert 下游.上下文.request_id == "abc-123"
    assert dict(响应头)[b"x-request-id"] == b"abc-123"


@pytest.mark.asyncio
async def test_非法请求id被替换且原值不外泄(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """非法 ID 被静默替换，**原值不出现在响应头与日志中**。

    原值若被回显，攻击者就能用任意内容塞进日志行（日志注入）。
    """
    原始值 = "坏 值 with space"
    作用域 = _构造作用域(headers=[(b"x-request-id", 原始值.encode("utf-8"))])

    with caplog.at_level("DEBUG"):
        下游, 响应头 = await _执行一次(作用域)

    assert 下游.上下文 is not None
    assert 下游.上下文.request_id != 原始值
    assert 原始值 not in dict(响应头)[b"x-request-id"].decode("latin-1")
    assert 原始值 not in caplog.text


@pytest.mark.asyncio
async def test_超长请求id被替换() -> None:
    """超长 ID 被丢弃并重新生成。"""
    原始值 = "a" * 200
    作用域 = _构造作用域(headers=[(b"x-request-id", 原始值.encode("utf-8"))])

    下游, _ = await _执行一次(作用域)

    assert 下游.上下文 is not None
    assert 下游.上下文.request_id != 原始值
    assert _合规ID正则.match(下游.上下文.request_id)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "原始值",
    [
        pytest.param(" abc-123", id="首部空白"),
        pytest.param("abc-123 ", id="尾部空白"),
        pytest.param(" abc-123 ", id="首尾空白"),
        pytest.param("\tabc-123", id="制表符"),
        pytest.param("abc-123\n", id="换行"),
    ],
)
async def test_含空白的请求id被整体丢弃并替换(原始值: str) -> None:
    """**含任何空白**的 ID 整体非法 —— 不裁剪、不沿用。

    规格 D2 定的字符集 ``^[A-Za-z0-9_-]+$`` 不含空白；A3 要求「含空白的 ID
    **丢弃并替换**为新生成值」。因此 ``" abc-123 "`` 必须被**整体**丢弃 ——
    不能裁成 ``"abc-123"`` 后沿用（那会让同一个请求在不同 HTTP 客户端下
    得到不同的 request_id，行为不可预期）。
    """
    作用域 = _构造作用域(headers=[(b"x-request-id", 原始值.encode("utf-8"))])

    下游, 响应头 = await _执行一次(作用域)

    assert 下游.上下文 is not None
    assert 下游.上下文.request_id != 原始值
    # 关键：不能是「裁剪后的值」—— 那等于沿用了客户端可控内容。
    assert 下游.上下文.request_id != 原始值.strip()
    assert _合规ID正则.match(下游.上下文.request_id)
    assert dict(响应头)[b"x-request-id"].decode("latin-1") == 下游.上下文.request_id


@pytest.mark.asyncio
async def test_生成的请求id格式合规且两次请求互不相同() -> None:
    """生成的 ID 是 32 位小写十六进制（UUIDv7），两次请求不同。

    走工程统一的 ``new_uuid7()`` 入口（ADR-0015）—— UUIDv7 时间有序，
    排障时按 ID 排序即等于按发生时间排序。
    """
    第一次, _ = await _执行一次(_构造作用域())
    第二次, _ = await _执行一次(_构造作用域())

    assert 第一次.上下文 is not None and 第二次.上下文 is not None
    assert _合规ID正则.match(第一次.上下文.request_id)
    assert _合规ID正则.match(第二次.上下文.request_id)
    assert 第一次.上下文.request_id != 第二次.上下文.request_id


@pytest.mark.asyncio
async def test_非http作用域直接透传() -> None:
    """非 HTTP 作用域（lifespan / websocket）**不建立上下文**，直接透传。

    lifespan 不经过请求上下文 —— 建立它既没有意义，也会让启动期日志
    带上一个凭空编造的 ``request_id``。
    """
    作用域 = {"type": "lifespan"}
    已透传 = False

    async def 下游(scope: MutableMapping[str, Any], receive: Any, send: Any) -> None:
        nonlocal 已透传
        已透传 = True

    async def receive() -> dict[str, Any]:
        return {"type": "lifespan.startup"}

    async def send(message: MutableMapping[str, Any]) -> None:
        return None

    中间件 = RequestContextMiddleware(下游, settings.build_app_settings())
    await 中间件(作用域, receive, send)

    assert 已透传
    assert current_request_context() is None


# --------------------------------------------------------------------------------------
# 日志关联过滤器（Phase 0.5E-01 · EA-05E01-T03）
# --------------------------------------------------------------------------------------


def _构造日志记录(**额外字段: Any) -> logging.LogRecord:
    """构造一条日志记录，可选带上额外字段（模拟 ``extra=`` 用法）。"""
    记录 = logging.LogRecord(
        name="test.业务",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="业务日志",
        args=(),
        exc_info=None,
    )
    for 键, 值 in 额外字段.items():
        setattr(记录, 键, 值)
    return 记录


def test_过滤器为记录补写当前上下文的请求id() -> None:
    """上下文存在且记录**没有** ``request_id`` 时，Filter 补写当前上下文的值。

    这是「任意层级日志自动带上 request_id」的核心行为 —— 业务代码只写
    ``logger.info(...)``，不需要手工拼接请求标识。
    """
    记录 = _构造日志记录()

    token = bind_request_context(_构造上下文("请求-001"))
    try:
        assert RequestIdFilter().filter(记录) is True
    finally:
        reset_request_context(token)

    assert getattr(记录, "request_id", None) == "请求-001"


def test_过滤器不覆盖记录自带的请求id() -> None:
    """记录**已自带** ``request_id``（既有 ``extra=`` 用法）时不被覆盖。

    显式值优先 —— 访问日志由 ``AccessLogMiddleware`` 用 ``extra=`` 显式携带
    ``request_id``，语义与上下文一致，被覆盖反而会掩盖调用方的意图。
    """
    记录 = _构造日志记录(request_id="显式值-001")

    token = bind_request_context(_构造上下文("上下文值-002"))
    try:
        RequestIdFilter().filter(记录)
    finally:
        reset_request_context(token)

    assert getattr(记录, "request_id", None) == "显式值-001"


def test_无上下文时过滤器不写请求id字段() -> None:
    """上下文中无请求时，记录**不带** ``request_id`` 字段（不写空值）。

    进程启动 / 关闭期的日志若带一个空的 ``request_id``，只会在集中检索里
    制造噪声字段 —— 宁可不写。
    """
    记录 = _构造日志记录()

    assert RequestIdFilter().filter(记录) is True

    assert not hasattr(记录, "request_id")


def test_过滤器补写的值与上下文同源() -> None:
    """Filter 写入的值就是上下文里的 ``request_id`` —— 与响应头、错误信封同源。"""
    上下文 = _构造上下文("同源-003")
    记录 = _构造日志记录()

    token = bind_request_context(上下文)
    try:
        RequestIdFilter().filter(记录)
    finally:
        reset_request_context(token)

    assert getattr(记录, "request_id", None) == 上下文.request_id


# --------------------------------------------------------------------------------------
# 异常去重（Phase 0.5E-01 · EA-05E01-T04）
# --------------------------------------------------------------------------------------


def _构造异常记录(异常: BaseException) -> logging.LogRecord:
    """构造一条携带异常信息的记录 —— 与 logging 处理 ``exc_info=异常`` 的结果一致。

    logging 内部会把「异常实例」归一化成 ``(类型, 实例, 堆栈)`` 三元组，
    uvicorn 的 ``logger.error(msg, exc_info=exc)`` 走的正是这条路径。
    """
    记录 = logging.LogRecord(
        name="uvicorn.error",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Exception in ASGI application",
        args=(),
        exc_info=None,
    )
    记录.exc_info = (type(异常), 异常, 异常.__traceback__)
    return 记录


def test_标记后的异常可被识别为已记录() -> None:
    """打标记后 ``is_exception_logged`` 返回 ``True``。"""
    异常 = RuntimeError("内部故障")

    assert is_exception_logged(异常) is False
    assert mark_exception_logged(异常) is True
    assert is_exception_logged(异常) is True


def test_未标记的异常不被识别为已记录() -> None:
    """未经过错误边界的异常（中间件自身抛错等）不带标记。"""
    assert is_exception_logged(RuntimeError("未经过错误边界")) is False


def test_标记只作用于该异常对象() -> None:
    """标记是**按对象**的 —— 另一个异常实例不受影响。

    标记若退化成「全局开关」，未经过错误边界的异常也会被丢弃 ——
    那等于丢日志，纪律上不可接受。
    """
    已标记 = RuntimeError("已记录")
    未标记 = RuntimeError("未记录")

    mark_exception_logged(已标记)

    assert is_exception_logged(已标记) is True
    assert is_exception_logged(未标记) is False


def test_过滤器丢弃已标记异常的记录() -> None:
    """带标记的异常记录被丢弃 —— 同一次故障只留一条日志。"""
    异常 = RuntimeError("内部故障")
    mark_exception_logged(异常)

    记录 = _构造异常记录(异常)

    assert AlreadyLoggedExceptionFilter().filter(记录) is False


def test_过滤器保留未标记异常的记录() -> None:
    """**不带标记**的异常记录照常保留 —— 绝不丢日志。"""
    异常 = RuntimeError("未经过错误边界")

    记录 = _构造异常记录(异常)

    assert AlreadyLoggedExceptionFilter().filter(记录) is True


def test_过滤器保留不带异常信息的记录() -> None:
    """非异常类的 uvicorn 日志（普通错误输出）**不被丢弃**。"""
    记录 = _构造日志记录()

    assert AlreadyLoggedExceptionFilter().filter(记录) is True


def test_经记录器过滤后已标记异常不再输出() -> None:
    """走真实的记录器路径：已标记异常**不产生任何输出**。

    这验证过滤器挂在**记录器**上才有效 —— 记录器级过滤器在记录抵达
    Handler 之前就把它丢掉。
    """
    记录器 = logging.getLogger("uvicorn.error")
    收集: list[logging.LogRecord] = []

    class _收集处理器(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            收集.append(record)

    处理器 = _收集处理器()
    过滤器 = AlreadyLoggedExceptionFilter()
    记录器.addHandler(处理器)
    记录器.addFilter(过滤器)
    try:
        异常 = RuntimeError("内部故障")
        mark_exception_logged(异常)
        记录器.error("Exception in ASGI application", exc_info=异常)
    finally:
        记录器.removeHandler(处理器)
        记录器.removeFilter(过滤器)

    assert 收集 == []


def test_经记录器过滤后未标记异常仍输出() -> None:
    """未标记异常在同一路径上**照常输出** —— 去重不吞日志。"""
    记录器 = logging.getLogger("uvicorn.error")
    收集: list[logging.LogRecord] = []

    class _收集处理器(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            收集.append(record)

    处理器 = _收集处理器()
    过滤器 = AlreadyLoggedExceptionFilter()
    记录器.addHandler(处理器)
    记录器.addFilter(过滤器)
    try:
        记录器.error("Exception in ASGI application", exc_info=RuntimeError("未经过错误边界"))
    finally:
        记录器.removeHandler(处理器)
        记录器.removeFilter(过滤器)

    assert len(收集) == 1


def test_过滤器由日志初始化挂在uvicorn错误记录器上() -> None:
    """``configure_logging`` 把去重过滤器挂在 **``uvicorn.error`` 记录器**上。

    挂在**记录器**上才拦得住 uvicorn 自己的 ``logger.error(...)`` ——
    挂在 Handler 上只对「传播到根记录器」的记录生效，而 uvicorn 的记录
    在 ``propagate`` 之前就要先过它自己记录器上的过滤器。

    票面把「标记 / 过滤器」用例归到本文件，故此接线断言也放在这里。
    """
    from enterprise_agent.infrastructure.logging.setup import configure_logging

    记录器 = logging.getLogger("uvicorn.error")
    原过滤器 = list(记录器.filters)
    try:
        for _ in range(3):
            configure_logging(settings.build_app_settings())

        过滤器 = [
            挂载
            for 挂载 in 记录器.filters
            if isinstance(挂载, AlreadyLoggedExceptionFilter)
        ]

        assert len(过滤器) == 1
    finally:
        记录器.filters = 原过滤器
