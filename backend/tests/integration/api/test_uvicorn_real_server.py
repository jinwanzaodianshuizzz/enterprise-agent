"""真实 uvicorn 进程下的异常去重验收
（Phase 0.5E-01 · EA-05E01-T06 补充 · Issue #44）。

**为什么需要这一层**：规格 A7 要求「同一次未预期异常**只产生一条**带
``request_id`` 与堆栈的日志记录」。但 ``tests/integration/api/test_request_context.py``
用的是**进程内 ASGI 调用**（``httpx.ASGITransport``）—— 它**不经过** uvicorn 的
``run_asgi``，因此**看不到** uvicorn 那条 "Exception in ASGI application"。
换句话说：进程内接缝只能验到「应用层记了一条」，验不到「uvicorn 没有再记一条」。

这条机制一旦失效（``configure_logging`` 改了 Filter 的挂载位置、
``uvicorn.error`` 记录器的 ``propagate`` 被改、标记原语失效……），
故障表现是「同一次故障在日志里出现两条」—— 排障时会被误判成**发生了两次故障**，
而这恰恰是本阶段要消灭的现象。这类回归**必须有守护**，不能只靠一次性人工实测。

**唯一接缝**：**真实 uvicorn 进程**（本仓库唯一会起真实端口的地方）——
用 ``uvicorn.Server`` 在后台线程里跑，端口由操作系统分配（``port=0``），
不与任何固定端口冲突。请求走真实 TCP + 真实 HTTP 协议。

**不引入新依赖**：``uvicorn`` 已是生产依赖；客户端复用 ``httpx``（已在依赖里）。

**三个观测点，缺一不可**（这是本用例最关键的设计，见下）：

1. **探针（记录器级过滤器，插在去重过滤器之前）** —— 证明 uvicorn
   **生成**了那条重复记录。
2. **``uvicorn.error`` 记录器自己的 Handler** —— 证明那条记录是否**被分发**。
3. **根记录器的 Handler** —— 证明那条记录是否**传播到了根**。

**为什么不能只看根收集器**：去重过滤器挂在**记录器**上，它返回 ``False`` 时
``Logger.handle`` 直接跳过 ``callHandlers`` —— 记录**根本不会**到任何 Handler。
于是「根收集器没收到」既可能是「被丢弃」，也可能是「压根没生成」，
还与「记录器级过滤器放行但传播被改」混在一起 —— 判别力为零。
而**记录器自身的 Handler 是唯一的单点判别**：去重放行它才被调用，
丢弃它永不触发。两者之间的差别**就是**去重是否生效。

**为什么探针必须排在去重过滤器前面**：``logging`` 按列表顺序依次调用记录器
上的过滤器，任一返回 ``False`` 即丢弃该记录、**后续过滤器不再执行**。
探针若排在后面，就永远看不到被丢弃的那条记录。

**全局状态必须还原**：应用的生命周期会调用 ``configure_logging``，
它是**进程级全局副作用**（改根记录器的 Handler / 级别、改 ``uvicorn.*``
记录器）。本模块用 :func:`_日志状态快照` 夹具在用例前后**完整还原**，
避免污染同进程内其它用例。
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.responses import StreamingResponse

from enterprise_agent.application.api.app import create_app

from ...settings import build_app_settings

pytestmark = [pytest.mark.integration, pytest.mark.contract]

#: 启动真实服务的最长等待时间（秒）—— 超时即判定启动失败。
启动超时秒 = 15.0

#: 等待 uvicorn **生成**重复记录的最长时间（秒）。
#:
#: 正常情况下是**毫秒级**（响应发出后随即记录）；给足余量只为容忍调度抖动，
#: 不为掩盖问题 —— 超时会**失败**而不是跳过。
生成等待秒 = 10.0

#: 生成之后、判定「**没有**被分发」前的**静默窗口**（秒）。
#:
#: 「不存在」只能靠「等足够久还没出现」来判定。但这里的等待**不是**盲猜：
#: 生成与分发发生在 ``logging`` 的**同一次调用、同一个线程**里
#: （``Logger.handle`` → ``Logger.filter`` → ``Logger.callHandlers``），
#: 中间**没有任何 I/O**。因此分发必然在生成后的**微秒级**内完成 ——
#: 0.5 秒的窗口已经是几个数量级的余量，而变异（去重失效）下
#: 分发会**立刻**发生，断言随即变红。
静默窗口秒 = 0.5

#: 等待记录**抵达**某处的最长等待时间（秒）—— 用于「必须抵达」的断言。
抵达等待秒 = 10.0

#: uvicorn 那条重复记录的固定文案（uvicorn 源码 ``h11_impl`` / ``httptools_impl``）。
重复记录文案 = "Exception in ASGI application"

#: 应用层异常记录里的 request_id 位置（``errors.py`` 的日志格式）。
请求ID模式 = re.compile(r"request_id=([0-9a-f]{32})")


# --------------------------------------------------------------------------------------
# 观测装置
# --------------------------------------------------------------------------------------


class _记录收集器(logging.Handler):
    """收集**抵达某个记录器**的日志记录。"""

    def __init__(self) -> None:
        super().__init__()
        self.记录: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.记录.append(record)


class _uvicorn探针(logging.Filter):
    """观测 ``uvicorn.error`` 记录器**生成**了哪些记录。

    **必须插在去重过滤器之前**（见模块文档）。
    """

    def __init__(self) -> None:
        super().__init__()
        self.条件 = threading.Condition()
        self.生成过: list[logging.LogRecord] = []

    def filter(self, record: logging.LogRecord) -> bool:
        """记录并放行（**不改变**原有的去重行为）。"""
        with self.条件:
            self.生成过.append(record)
            self.条件.notify_all()
        return True

    def 等到生成(
        self,
        判定: Callable[[logging.LogRecord], bool],
        超时秒: float,
    ) -> list[logging.LogRecord]:
        """等待出现满足 ``判定`` 的**已生成**记录，返回全部命中项。

        超时则返回空列表（由调用方断言失败）。
        """
        截止 = time.monotonic() + 超时秒
        with self.条件:
            while True:
                命中 = [记录 for 记录 in self.生成过 if 判定(记录)]
                if 命中:
                    return 命中
                剩余 = 截止 - time.monotonic()
                if 剩余 <= 0:
                    return []
                self.条件.wait(剩余)


def _轮询抵达(
    收集器: _记录收集器,
    判定: Callable[[logging.LogRecord], bool],
    超时秒: float,
) -> list[logging.LogRecord]:
    """轮询等待满足 ``判定`` 的记录**抵达** ``收集器``，返回全部命中项。

    「必须抵达」类断言用它 —— 需要**等到**记录真的分发过来。
    """
    截止 = time.monotonic() + 超时秒
    while True:
        命中 = [记录 for 记录 in list(收集器.记录) if 判定(记录)]
        if 命中:
            return 命中
        if time.monotonic() >= 截止:
            return []
        time.sleep(0.01)


def _静默窗口(收集器: _记录收集器) -> list[logging.LogRecord]:
    """在静默窗口内观察 ``收集器``，返回期间出现的命中记录。

    用于「**不该**出现」的断言：先确认上游事件**已发生**（生成），
    再给下游（分发）一个**足够长**的观察窗口，仍未出现才算真的没有。
    """
    time.sleep(静默窗口秒)
    return list(收集器.记录)


# --------------------------------------------------------------------------------------
# 夹具
# --------------------------------------------------------------------------------------


@pytest.fixture
def _日志状态快照() -> Iterator[None]:
    """把进程级日志状态完整快照并在退出时还原。

    **为什么必须还原**：应用的生命周期会调用 ``configure_logging`` ——
    它改的是**根记录器**与 ``uvicorn.*`` 记录器（进程级全局状态）。
    不还原的话，同进程内后续用例会看到被改过的级别 / Handler，
    表现为「单跑全绿、一起跑红」这类最难排查的问题。

    还原范围：根记录器的 Handler 列表与级别；``uvicorn`` / ``uvicorn.error``
    / ``uvicorn.access`` 三个记录器的 Handler、级别、``propagate`` 与
    ``uvicorn.error`` 上的过滤器。
    """
    根 = logging.getLogger()
    根快照 = (list(根.handlers), 根.level)
    记录器快照: dict[str, tuple[Any, ...]] = {}
    for 名称 in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        记录器 = logging.getLogger(名称)
        记录器快照[名称] = (
            list(记录器.handlers),
            记录器.level,
            记录器.propagate,
            list(记录器.filters),
        )
    try:
        yield
    finally:
        根.handlers = 根快照[0]
        根.setLevel(根快照[1])
        for 名称, (处理器列表, 级别, 传播, 过滤器) in 记录器快照.items():
            记录器 = logging.getLogger(名称)
            记录器.handlers = 处理器列表
            记录器.setLevel(级别)
            记录器.propagate = 传播
            记录器.filters = 过滤器


@pytest.fixture
def 真实服务(
    _日志状态快照: None,
) -> Iterator[tuple[str, _记录收集器, _记录收集器, _uvicorn探针]]:
    """在后台线程里跑一个**真实 uvicorn 服务**，产出基址与三套观测装置。

    观测装置依次为：``uvicorn.error`` 记录器的 Handler（判别「是否被分发」）、
    根记录器的 Handler（判别「是否传播到根」）、``uvicorn.error`` 记录器上的
    探针过滤器（判别「是否生成」）。

    **为什么放后台线程**：uvicorn 的 ``capture_signals`` 只在**主线程**里
    接管 ``SIGINT`` / ``SIGTERM``。pytest 跑在主线程 —— 若让 uvicorn 直接在
    主线程的服务循环里接管信号，会把 pytest 自己的 Ctrl-C 语义搅乱。
    放到后台线程后，uvicorn 检测到「非主线程」便**不接管信号**。

    **为什么 ``port=0``**：由操作系统分配端口，不与任何固定端口冲突，
    也不会与本机既有服务（开发栈的 8000、测试栈的 15432 / 16379）撞车。

    **为什么关掉 uvicorn 自带的日志配置**（``log_config=None``）：uvicorn 默认
    会在启动时用 ``dictConfig`` 重置日志系统 —— 那会**清掉本用例挂在根
    记录器上的收集器**。关掉之后，uvicorn 的记录经由应用自己的
    ``configure_logging`` 统一走根记录器，与生产形态一致。
    """
    应用 = create_app(build_app_settings())
    应用.add_api_route("/测试/未预期异常", _抛未预期异常, methods=["GET"])
    应用.add_api_route("/测试/流中异常", _流中异常, methods=["GET"])

    配置 = uvicorn.Config(
        应用,
        host="127.0.0.1",
        port=0,
        log_config=None,
        access_log=False,
    )
    服务 = uvicorn.Server(配置)
    线程 = threading.Thread(target=服务.run, daemon=True, name="ea-真实uvicorn")
    线程.start()

    截止 = time.monotonic() + 启动超时秒
    while not 服务.started and time.monotonic() < 截止:
        if not 线程.is_alive():
            pytest.fail("真实 uvicorn 线程在启动完成前退出")
        time.sleep(0.02)
    if not 服务.started:
        服务.should_exit = True
        线程.join(timeout=5)
        pytest.fail(f"真实 uvicorn 在 {启动超时秒} 秒内未启动完成")

    端口 = 服务.servers[0].sockets[0].getsockname()[1]
    基址 = f"http://127.0.0.1:{端口}"

    # 服务已启动 —— ``configure_logging`` 已随生命周期执行完毕，
    # 此时挂观测装置，才不会被启动期的日志配置重置冲掉。
    记录器收集器 = _记录收集器()
    根收集器 = _记录收集器()
    探针 = _uvicorn探针()
    uvicorn错误 = logging.getLogger("uvicorn.error")
    uvicorn错误.addHandler(记录器收集器)
    uvicorn错误.filters.insert(0, 探针)
    logging.getLogger().addHandler(根收集器)
    try:
        yield 基址, 记录器收集器, 根收集器, 探针
    finally:
        uvicorn错误.filters.remove(探针)
        uvicorn错误.removeHandler(记录器收集器)
        logging.getLogger().removeHandler(根收集器)
        服务.should_exit = True
        线程.join(timeout=10)


# --------------------------------------------------------------------------------------
# 测试专用路由
# --------------------------------------------------------------------------------------


async def _抛未预期异常() -> None:
    """抛出未预期异常 —— 走错误边界的**标准路径**。"""
    raise RuntimeError("测试用未预期异常")


async def _流中异常() -> StreamingResponse:
    """先开始响应、再抛异常 —— 走**未经错误边界记录**的路径。

    错误边界只在「响应尚未开始」时记录并打标记；响应已开始时它不记录、
    不打标记，异常继续上抛。此时 uvicorn 那条记录是**唯一**一条 ——
    过滤器**必须**保留它（绝不丢日志）。
    """

    async def _生成器() -> Any:
        yield b"partial"
        raise RuntimeError("测试用流中异常")

    return StreamingResponse(_生成器(), media_type="text/plain")


# --------------------------------------------------------------------------------------
# 断言辅助
# --------------------------------------------------------------------------------------


def _是重复记录(记录: logging.LogRecord) -> bool:
    """是否 uvicorn 那条 "Exception in ASGI application"。"""
    return 重复记录文案 in 记录.getMessage()


def _带异常的记录(收集器: _记录收集器) -> list[logging.LogRecord]:
    """挑出**携带异常堆栈**的记录 —— 即「故障现场」类记录。"""
    return [记录 for 记录 in 收集器.记录 if 记录.exc_info]


# --------------------------------------------------------------------------------------
# A7 —— 真实进程下的异常去重
# --------------------------------------------------------------------------------------


def test_A7_真实进程下同一次异常只产生一条记录(
    真实服务: tuple[str, _记录收集器, _记录收集器, _uvicorn探针],
) -> None:
    """A7：未预期异常在真实 uvicorn 进程里**只产生一条**带堆栈的记录。

    应用层错误边界记一条（含 ``request_id`` 与堆栈），随后异常照旧上抛；
    uvicorn 的 ``run_asgi`` 会**无条件**再记一条 "Exception in ASGI application"
    —— 那条**必须被丢弃**（已被应用层记录过）。

    这是进程内 ASGI 调用**看不到**的一层：它不经过 uvicorn 的 ``run_asgi``。
    """
    基址, 记录器收集器, 根收集器, 探针 = 真实服务

    with httpx.Client(base_url=基址, timeout=10.0) as 客户端:
        响应 = 客户端.get("/测试/未预期异常")

    assert 响应.status_code == 500, "未预期异常应产出 500 统一信封"
    信封 = 响应.json()
    响应头ID = 响应.headers.get("x-request-id")
    assert 响应头ID, "响应头缺少 X-Request-ID"
    assert 信封["error"]["request_id"] == 响应头ID, "响应头与信封的 request_id 不一致"

    # 第一步：确认 uvicorn **确实生成**了那条重复记录 ——
    # 否则「没被分发」可能只是「压根没生成」，证明不了去重生效。
    生成的重复 = 探针.等到生成(_是重复记录, 生成等待秒)
    assert len(生成的重复) == 1, (
        f"uvicorn 应生成 1 条重复异常记录，实际 {len(生成的重复)} 条"
    )

    # 第二步（关键）：那条记录**不能**被分发到 ``uvicorn.error`` 的 Handler。
    # 去重过滤器挂在记录器上，返回 False 时 ``Logger.handle`` 跳过
    # ``callHandlers`` —— 记录器自己的 Handler 永不触发。这是最精确的判别点。
    记录器上的重复 = _静默窗口(记录器收集器)
    分发到的重复 = [记录 for 记录 in 记录器上的重复 if _是重复记录(记录)]
    assert not 分发到的重复, (
        "uvicorn 的重复异常记录未被丢弃 —— 同一次故障出现了两条日志"
    )

    # 第三步：它也不该传播到根记录器。
    根上的重复 = [记录 for 记录 in _静默窗口(根收集器) if _是重复记录(记录)]
    assert not 根上的重复, "uvicorn 的重复异常记录传播到了根记录器"

    # 第四步：整场只有一条「带堆栈的故障现场」记录。
    故障现场 = _带异常的记录(根收集器)
    assert len(故障现场) == 1, f"应只有 1 条带堆栈的记录，实际 {len(故障现场)} 条"

    # 第五步：应用层那条必须带 request_id，且与响应头 / 信封同值。
    应用层记录 = [
        记录 for 记录 in 根收集器.记录 if 记录.name.endswith("api.errors") and 记录.exc_info
    ]
    assert len(应用层记录) == 1, f"应用层异常记录应有 1 条，实际 {len(应用层记录)} 条"
    匹配 = 请求ID模式.search(应用层记录[0].getMessage())
    assert 匹配 is not None, "应用层异常记录里没有 request_id"
    assert 匹配.group(1) == 响应头ID, "异常日志中的 request_id 与响应头不一致"


def test_A7_真实进程下未经过错误边界的异常不被丢弃(
    真实服务: tuple[str, _记录收集器, _记录收集器, _uvicorn探针],
) -> None:
    """A7 反向：未经错误边界记录的异常，uvicorn 那条**必须保留**。

    「响应已开始后抛出」这条路径上，错误边界**不记录也不打标记**
    （那条 uvicorn 记录是唯一的现场，绝不能丢）。
    """
    基址, 记录器收集器, 根收集器, 探针 = 真实服务

    with (
        httpx.Client(base_url=基址, timeout=10.0) as 客户端,
        pytest.raises(httpx.RemoteProtocolError),
    ):
        客户端.get("/测试/流中异常")

    生成的重复 = 探针.等到生成(_是重复记录, 生成等待秒)
    assert len(生成的重复) == 1, (
        f"uvicorn 应生成 1 条异常记录，实际 {len(生成的重复)} 条"
    )

    # 这条记录**必须**被分发到 ``uvicorn.error`` 的 Handler（去重不得误伤）。
    分发到的重复 = _轮询抵达(记录器收集器, _是重复记录, 抵达等待秒)
    assert len(分发到的重复) == 1, (
        f"未经错误边界的异常，其 uvicorn 记录必须保留 1 条，实际 {len(分发到的重复)} 条"
    )

    # 也**必须**传播到根记录器 —— 否则排障时根本看不到。
    根上的重复 = _轮询抵达(根收集器, _是重复记录, 抵达等待秒)
    assert len(根上的重复) == 1, (
        f"未经错误边界的异常，其记录必须传播到根记录器，实际 {len(根上的重复)} 条"
    )

    故障现场 = _带异常的记录(根收集器)
    assert len(故障现场) == 1, f"应只有 1 条带堆栈的记录，实际 {len(故障现场)} 条"
