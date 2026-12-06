"""MQ 窄接口（``MessagePort``）的单元测试
（Phase 2.0b · 切片 B · EA-2B0-T03）。

覆盖票面要求的三组断言：

1. **协议的方法签名逐个断言（不多不少）** —— 只有 ``publish`` 与
   ``consume`` 两个能力；参数名、参数种类、返回类型**逐字**固定；
2. **DTO 字段集精确比对** —— ``ReceivedMessage`` 恰为
   ``body`` / ``routing_key`` / ``delivery_tag`` / ``redelivered`` 四个；
3. **零越界依赖** —— 端口模块**零** ``aio_pika`` import、
   **零** ``harness`` / ``application`` import。

**为什么用 AST 判定依赖** —— 文本 grep 会命中注释与 docstring
（本仓库的注释全是中文，经常正当地提到 ``aio_pika``）。
文本扫描会被绕开，守卫就形同虚设（与 ``test_architecture_imports.py``
同源的理由）。
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
from pathlib import Path
from typing import get_type_hints

import pytest

from enterprise_agent.runtime.ports.messaging_port import (
    MessageHandler,
    MessagePort,
    ReceivedMessage,
)

pytestmark = [pytest.mark.unit]

#: 被测模块的源码路径。
模块路径 = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "enterprise_agent"
    / "runtime"
    / "ports"
    / "messaging_port.py"
)


def _导入的顶层包() -> set[str]:
    """返回模块源码里 import 到的**顶层包名**集合。"""
    树 = ast.parse(模块路径.read_text(encoding="utf-8"))
    包名: set[str] = set()
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Import):
            包名.update(别名.name.split(".")[0] for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom) and 节点.level == 0 and 节点.module:
            包名.add(节点.module.split(".")[0])
    return 包名


# --------------------------------------------------------------------------------------
# 协议的方法签名
# --------------------------------------------------------------------------------------


def test_协议是_protocol() -> None:
    """端口是 ``Protocol`` —— 结构化子类型，实现方不必显式继承。"""
    assert getattr(MessagePort, "_is_protocol", False) is True


def test_协议的能力恰为两个() -> None:
    """**不多不少** —— 只有 ``publish`` 与 ``consume``。"""
    成员 = {名 for 名 in vars(MessagePort) if not 名.startswith("_")}
    assert 成员 == {"publish", "consume"}


def test_发布签名逐字固定() -> None:
    """``publish(routing_key, body, *, message_type) -> None``。"""
    签名 = inspect.signature(MessagePort.publish)

    assert list(签名.parameters) == ["self", "routing_key", "body", "message_type"]
    assert 签名.parameters["routing_key"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert 签名.parameters["body"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert 签名.parameters["message_type"].kind is inspect.Parameter.KEYWORD_ONLY

    提示 = get_type_hints(MessagePort.publish)
    assert 提示["routing_key"] is str
    assert 提示["body"] is str
    assert 提示["message_type"] is str
    assert 提示["return"] is type(None)


def test_发布是协程() -> None:
    """发布是网络 IO —— 必须是 ``async``。"""
    assert inspect.iscoroutinefunction(MessagePort.publish)


def test_消费签名逐字固定() -> None:
    """``consume(queue, *, handler) -> AsyncIterator[ReceivedMessage]``。"""
    签名 = inspect.signature(MessagePort.consume)

    assert list(签名.parameters) == ["self", "queue", "handler"]
    assert 签名.parameters["queue"].kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    assert 签名.parameters["handler"].kind is inspect.Parameter.KEYWORD_ONLY

    提示 = get_type_hints(MessagePort.consume)
    assert 提示["queue"] is str
    # 类型别名在 ``get_type_hints`` 里被**展开** —— 按值比对，不按 identity。
    assert 提示["handler"] == MessageHandler
    assert 提示["return"] is not None
    assert "AsyncIterator" in str(提示["return"])


def test_消费不是协程而是返回异步迭代器() -> None:
    """``consume`` 返回迭代器本身 —— 调用方 ``async for`` 直接驱动。

    若它是协程，调用方得先 ``await`` 才能拿到迭代器 ——
    多一次无意义的等待，也让「拿到即开始消费」这件事变模糊。
    """
    assert not inspect.iscoroutinefunction(MessagePort.consume)


def test_端口不传租户与身份() -> None:
    """签名里**没有** ``tenant_id`` / ``user_id`` —— 消息里的标识符不可信。"""
    全部参数: set[str] = set()
    for 名 in ("publish", "consume"):
        全部参数.update(inspect.signature(getattr(MessagePort, 名)).parameters)

    assert "tenant_id" not in 全部参数
    assert "user_id" not in 全部参数


# --------------------------------------------------------------------------------------
# DTO 字段集
# --------------------------------------------------------------------------------------


def test_dto字段集精确比对() -> None:
    """``ReceivedMessage`` 恰为四个字段，顺序固定。"""
    字段 = dataclasses.fields(ReceivedMessage)

    assert [字段项.name for 字段项 in 字段] == [
        "body",
        "routing_key",
        "delivery_tag",
        "redelivered",
    ]
    # 字段类型用**字符串**比对 —— 本模块开了 ``from __future__ import
    # annotations``，dataclass 记录的是注解文本而非类型对象。
    assert [字段项.type for 字段项 in 字段] == ["str", "str", "int", "bool"]


def test_dto是不可变的() -> None:
    """消息在队列里会被多个环节各读一遍 —— 可变对象让「谁改的」无从追溯。"""
    消息 = ReceivedMessage(
        body="{}",
        routing_key="task.created",
        delivery_tag=1,
        redelivered=False,
    )

    with pytest.raises(dataclasses.FrozenInstanceError):
        消息.body = "{}"  # type: ignore[misc]


def test_dto不接受多余字段() -> None:
    """构造参数恰为四个 —— 多传一个即 ``TypeError``。"""
    消息 = ReceivedMessage(
        body="{}",
        routing_key="task.created",
        delivery_tag=1,
        redelivered=False,
    )

    assert 消息.body == "{}"
    with pytest.raises(TypeError):
        ReceivedMessage(  # type: ignore[call-arg]
            body="{}",
            routing_key="task.created",
            delivery_tag=1,
            redelivered=False,
            extra="越界",
        )


# --------------------------------------------------------------------------------------
# 依赖边界
# --------------------------------------------------------------------------------------


def test_端口零_aio_pika_import() -> None:
    """``aio_pika`` 的合法归属只有 ``infrastructure/rabbitmq/``。"""
    assert "aio_pika" not in _导入的顶层包()


def test_端口零_harness与_application_import() -> None:
    """Ports 是 Runtime 提供、Harness 依赖的通道 —— 不能反向依赖。"""
    包名 = _导入的顶层包()

    assert "harness" not in 包名
    assert "application" not in 包名


def test_端口零基础设施_import() -> None:
    """端口是**中立契约** —— 既不依赖 SDK，也不依赖基础设施实现。"""
    assert "infrastructure" not in _导入的顶层包()
