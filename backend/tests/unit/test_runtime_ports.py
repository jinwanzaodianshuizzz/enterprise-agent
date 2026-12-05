"""Runtime Ports 协议与 DTO 的单元测试（Phase 2.0A · EA-2A0-T07）。

覆盖：两个主题文件与四个导出存在、Protocol 方法集与规格 §11.3 一致、
签名中不出现 ``*Record``、DTO 不可变且字段集恰为规格 §11.4、
``EventPort.publish`` 不暴露 ``seq`` 参数，以及「``runtime/ports/`` 零
``harness`` import、零 Runtime 实现模块 import」的架构断言。

**为什么架构断言也放这里** —— 边界文档 §3.3 的「无循环」「单向」是
Ports 目录**唯一**的承载物；守卫若不在此处，就没人拦得住下一次
「顺手 import 一下 Repository」。

**用 AST 而不是文本 grep** —— 与既有架构守卫
（``tests/unit/test_architecture_imports.py``）同一判定风格：文本扫描会
命中注释与文档字符串，把正当说明判成违规，守卫就会被绕开。
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, get_args, get_origin, get_type_hints

import pytest

from enterprise_agent.runtime import ports
from enterprise_agent.runtime.ports import (
    CheckpointRefInfo,
    CheckpointRefPort,
    EventInfo,
    EventPort,
)

from .._support.imports import 收集导入

pytestmark = pytest.mark.unit

#: Runtime 的**实现模块**子包名 —— ``runtime/ports/`` 不得 import 其中任何一个。
#:
#: ``ports`` 自身不在此列 —— 端口内部互相引用是允许的。
_RUNTIME实现子包 = frozenset(
    {
        "checkpoint",
        "event",
        "lease",
        "outbox",
        "recovery",
        "run",
        "scheduler",
        "session",
        "task",
        "worker",
    }
)


def _ports目录() -> Path:
    """返回 ``runtime/ports/`` 包目录。"""
    return Path(inspect.getfile(ports)).parent


def _源码文件() -> list[Path]:
    """返回 ``runtime/ports/`` 下的全部 ``.py`` 文件。"""
    return sorted(_ports目录().rglob("*.py"))


def _导入的模块(路径: Path) -> list[tuple[str, int]]:
    """提取该文件里的全部 import 目标，返回 ``(模块名, 相对层级)`` 列表。

    相对导入的层级：``0`` 表示绝对导入，``1`` 表示 ``from . import x``
    （仍在 ``ports`` 包内），``2`` 及以上表示**跳出** ``ports`` 包。

    **共用原语** —— AST 扫描收敛在 ``tests/_support/imports.py``，
    本文件不再自带一份（第三份复制会让三处判定逐渐分叉）。
    """
    return [(记录.模块名, 记录.相对层级) for 记录 in 收集导入(路径.read_text(encoding="utf-8"))]


# --------------------------------------------------------------------------------------
# 文件与导出（票据 §3 / §5）
# --------------------------------------------------------------------------------------


def test_两个主题文件存在() -> None:
    """``checkpoint_port.py`` 与 ``event_port.py`` 两个主题文件存在。"""
    目录 = _ports目录()

    assert (目录 / "checkpoint_port.py").is_file()
    assert (目录 / "event_port.py").is_file()


def test_包导出四个符号() -> None:
    """``runtime.ports`` 导出两个协议与两个 DTO。"""
    导出 = set(ports.__all__)

    assert {"CheckpointRefPort", "EventPort", "CheckpointRefInfo", "EventInfo"} <= 导出


def test_导出的符号与实际对象一致() -> None:
    """导出的名字必须真的绑定到对应对象上（防止 ``__all__`` 写了但没导入）。"""
    assert ports.CheckpointRefPort is CheckpointRefPort
    assert ports.EventPort is EventPort
    assert ports.CheckpointRefInfo is CheckpointRefInfo
    assert ports.EventInfo is EventInfo


# --------------------------------------------------------------------------------------
# Protocol 方法集（规格 §11.3）
# --------------------------------------------------------------------------------------


def test_CheckpointRefPort方法集与规格一致() -> None:
    """``CheckpointRefPort`` 恰有三个方法，参数名与顺序与规格 §11.3 一致。"""
    方法集 = {
        名称: list(inspect.signature(getattr(CheckpointRefPort, 名称)).parameters)
        for 名称 in ("register_reference", "list_by_run", "find_by_checkpoint")
    }

    assert 方法集 == {
        "register_reference": [
            "self",
            "task_id",
            "run_id",
            "thread_id",
            "checkpoint_id",
            "checkpoint_ns",
            "metadata",
        ],
        "list_by_run": ["self", "run_id"],
        "find_by_checkpoint": ["self", "thread_id", "checkpoint_id"],
    }


def test_CheckpointRefPort返回值注解符合规格() -> None:
    """返回值只用 ports DTO + 标量，不出现 ``*Record``，也不用裸 dict。"""
    注解 = get_type_hints(CheckpointRefPort.register_reference)
    assert 注解["return"] is CheckpointRefInfo

    注解 = get_type_hints(CheckpointRefPort.list_by_run)
    返回 = 注解["return"]
    assert get_origin(返回) is Sequence
    assert get_args(返回) == (CheckpointRefInfo,)

    注解 = get_type_hints(CheckpointRefPort.find_by_checkpoint)
    assert 注解["return"] == CheckpointRefInfo | None


def test_EventPort方法集与规格一致() -> None:
    """``EventPort`` 恰有 ``publish`` 一个方法，参数名与规格 §11.3 一致。"""
    方法 = EventPort.publish

    assert list(inspect.signature(方法).parameters) == [
        "self",
        "task_id",
        "event_type",
        "payload",
        "run_id",
    ]


def test_EventPort_publish返回值是EventInfo() -> None:
    """``publish`` 返回 ``EventInfo``。"""
    assert get_type_hints(EventPort.publish)["return"] is EventInfo


def test_EventPort_publish不暴露seq参数() -> None:
    """``publish`` **不得**暴露 ``seq`` 参数 —— 序号分配权收在实现方一处。

    若调用方各自传 ``seq``，两个调用方会各自算序号并直接撞
    ``(task_id, seq)`` 唯一约束（规格 §11.3）。
    """
    参数 = inspect.signature(EventPort.publish).parameters

    assert "seq" not in 参数


@pytest.mark.parametrize(
    ("协议", "方法名"),
    [
        (CheckpointRefPort, "register_reference"),
        (CheckpointRefPort, "list_by_run"),
        (CheckpointRefPort, "find_by_checkpoint"),
        (EventPort, "publish"),
    ],
)
def test_端口签名不承载租户身份与执行权令牌(协议: Any, 方法名: str) -> None:
    """Protocol 签名**不得**出现 ``tenant_id`` / ``session_id`` / ``fencing_token``。

    **理由**（规格 §11.3.1）：

    - ``tenant_id`` / ``session_id`` 在 DDL 里是 NOT NULL，但它们
      **由 Runtime 实现方从 ``task_id`` 反查** —— 若成为签名参数，
      租户身份就变成调用方可填的字段，填错即跨租户写入
      （CLAUDE.md §4 红线 6：可信身份由服务端注入，LLM 不可修改）；
    - ``fencing_token`` 的「必要时校验」由**实现方**判定最准
      （CLAUDE.md §5.9）—— 塞进签名会强迫所有调用方都传，
      而启动阶段的事件本就没有执行权令牌。

    **这是反向断言** —— 防止后续切片「顺手」把这些参数加回来。
    """
    参数 = inspect.signature(getattr(协议, 方法名)).parameters

    违规 = [名 for 名 in ("tenant_id", "session_id", "fencing_token") if 名 in 参数]

    assert 违规 == [], f"{协议.__name__}.{方法名} 不得承载 {违规}"


def test_EventPort_publish的run_id可省略() -> None:
    """``run_id`` 默认 ``None`` —— 事件可挂在 Task 上而不属于某个 Run。"""
    参数 = inspect.signature(EventPort.publish).parameters["run_id"]

    assert 参数.default is None


def test_协议签名中不出现Record类型() -> None:
    """签名里不得出现 ``*Record`` —— 那是 Runtime 内部数据结构的形状。"""
    违规: list[str] = []
    for 协议 in (CheckpointRefPort, EventPort):
        for 名称, 成员 in vars(协议).items():
            if 名称.startswith("_") or not callable(成员):
                continue
            文本 = str(getattr(成员, "__annotations__", {}))
            if "Record" in 文本:
                违规.append(f"{协议.__name__}.{名称} → {文本}")
    assert 违规 == []


def test_协议签名中不出现裸dict返回值() -> None:
    """结构化返回值不得用裸 ``dict`` —— 字段名会变成运行时才炸的字符串。"""
    for 协议 in (CheckpointRefPort, EventPort):
        for 名称, 成员 in vars(协议).items():
            if 名称.startswith("_") or not callable(成员):
                continue
            返回 = get_type_hints(成员).get("return")
            assert 返回 is not dict, f"{协议.__name__}.{名称} 返回裸 dict"


# --------------------------------------------------------------------------------------
# DTO（规格 §11.4）
# --------------------------------------------------------------------------------------


def test_CheckpointRefInfo字段集恰为规格所列() -> None:
    """字段集**恰为规格 §11.4** —— 多一个少一个都失败。"""
    assert {字段.name for 字段 in dataclasses.fields(CheckpointRefInfo)} == {
        "id",
        "task_id",
        "run_id",
        "thread_id",
        "checkpoint_id",
        "checkpoint_ns",
        "metadata",
    }


def test_CheckpointRefInfo字段顺序与规格一致() -> None:
    """字段顺序与规格 §11.4 的表格顺序一致（可读性契约）。"""
    assert [字段.name for 字段 in dataclasses.fields(CheckpointRefInfo)] == [
        "id",
        "task_id",
        "run_id",
        "thread_id",
        "checkpoint_id",
        "checkpoint_ns",
        "metadata",
    ]


def test_EventInfo字段集恰为规格所列() -> None:
    """字段集**恰为规格 §11.4**。"""
    assert {字段.name for 字段 in dataclasses.fields(EventInfo)} == {
        "id",
        "task_id",
        "run_id",
        "seq",
        "event_type",
        "created_at",
    }


def test_EventInfo字段顺序与规格一致() -> None:
    """字段顺序与规格 §11.4 的表格顺序一致。"""
    assert [字段.name for 字段 in dataclasses.fields(EventInfo)] == [
        "id",
        "task_id",
        "run_id",
        "seq",
        "event_type",
        "created_at",
    ]


def test_两个DTO都不可变() -> None:
    """DTO 必须是 ``frozen=True`` —— 跨层契约不容许执行途中被改写。"""
    # 用 vars() 取 dataclass 参数 —— 避免对 __dataclass_params__ 施加类型忽略。
    assert vars(CheckpointRefInfo)["__dataclass_params__"].frozen is True
    assert vars(EventInfo)["__dataclass_params__"].frozen is True


def test_DTO不可变性被实际拒绝() -> None:
    """不可变不只是标志位 —— 改写字段必须真的抛错。"""
    引用 = CheckpointRefInfo(
        id="ref-1",
        task_id="task-1",
        run_id="run-1",
        thread_id="thread-1",
        checkpoint_id="cp-1",
        checkpoint_ns=None,
        metadata=None,
    )

    # 字段名走变量：frozen dataclass 的属性赋值被 mypy 判为只读，
    # 而 setattr 常量实参被 ruff B010 拦下 —— 变量写法两边都不必压制。
    字段名 = "task_id"
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(引用, 字段名, "task-2")


def test_DTO字段类型注解符合规格() -> None:
    """DTO 字段的类型注解符合规格 §11.4 的字段语义。"""
    引用注解 = get_type_hints(CheckpointRefInfo)
    assert 引用注解["id"] is str
    assert 引用注解["task_id"] is str
    assert 引用注解["run_id"] is str
    assert 引用注解["thread_id"] is str
    assert 引用注解["checkpoint_id"] is str
    assert 引用注解["checkpoint_ns"] == str | None
    assert 引用注解["metadata"] == dict[str, Any] | None

    事件注解 = get_type_hints(EventInfo)
    assert 事件注解["id"] is str
    assert 事件注解["task_id"] is str
    assert 事件注解["run_id"] == str | None
    assert 事件注解["seq"] is int
    assert 事件注解["event_type"] is str
    assert 事件注解["created_at"] is datetime


def test_DTO不承载ORM类型() -> None:
    """DTO 不得出现 ``uuid.UUID`` —— 跨层不泄漏 ORM 类型。"""
    for DTO in (CheckpointRefInfo, EventInfo):
        for 名称, 注解 in get_type_hints(DTO).items():
            assert "UUID" not in str(注解), f"{DTO.__name__}.{名称} 泄漏 ORM 类型"


# --------------------------------------------------------------------------------------
# 架构断言（边界文档 §3.3）
# --------------------------------------------------------------------------------------


def test_ports目录零harness_import() -> None:
    """``runtime/ports/`` **零** ``harness`` import（边界文档 §3.3「无循环」）。"""
    违规: list[str] = []
    for 路径 in _源码文件():
        for 模块, 层级 in _导入的模块(路径):
            if "harness" in 模块.split("."):
                违规.append(f"{路径.name}: {模块}")
            if 层级 >= 1 and any(段 == "harness" for 段 in 模块.split(".")):
                违规.append(f"{路径.name}: 相对导入 {模块}")
    assert 违规 == [], f"runtime/ports/ 存在 harness import：{违规}"


def test_ports目录零Runtime实现模块import() -> None:
    """``runtime/ports/`` **不得** import Runtime 实现模块（协议与实现分离）。"""
    违规: list[str] = []
    for 路径 in _源码文件():
        for 模块, 层级 in _导入的模块(路径):
            if 层级 == 0 and 模块.startswith("enterprise_agent.runtime."):
                子包 = 模块.split(".")[2]
                if 子包 in _RUNTIME实现子包:
                    违规.append(f"{路径.name}: {模块}")
            # 相对导入跳出 ports 包（层级 ≥ 2）—— 一律违规。
            if 层级 >= 2:
                违规.append(f"{路径.name}: 相对导入跳出 ports 包 → {模块}")
    assert 违规 == [], f"runtime/ports/ 存在 Runtime 实现模块 import：{违规}"


def test_shared目录不含Protocol() -> None:
    """``shared/`` **不得**定义 Protocol / ABC（``CLAUDE.md`` §5.9）。

    ``shared/`` 只放真正跨层通用的基础类型，**不作为所有 Protocol 的
    默认存放位置** —— 协议与 DTO 留在 ``runtime/ports/`` 内。

    **实际扫描而非断言路径名** —— 断言「``shared/`` 的某次父目录名叫
    ``ports``」只证明了构造方式，没有守护价值：即便有人把某个 Protocol
    挪进 ``shared/``，该断言也照样成立。这里改为**扫描 ``shared/`` 下
    全部模块，找出任何按类定义的 Protocol / ABC 基类**。
    """
    共享包 = importlib.import_module("enterprise_agent.shared")
    assert 共享包.__file__ is not None, "enterprise_agent.shared 必须是真实包"
    共享目录 = Path(共享包.__file__).parent
    违规: list[str] = []

    for 路径 in sorted(共享目录.rglob("*.py")):
        树 = ast.parse(路径.read_text(encoding="utf-8"))
        for 节点 in ast.walk(树):
            if not isinstance(节点, ast.ClassDef):
                continue
            基类 = [基.id if isinstance(基, ast.Name) else "" for 基 in 节点.bases]
            基类 += [
                基.attr if isinstance(基, ast.Attribute) else ""
                for 基 in 节点.bases
            ]
            if any(名 in {"Protocol", "ABC", "ABCMeta"} for 名 in 基类):
                违规.append(f"{路径.name}::{节点.name}")

    assert 违规 == [], f"shared/ 不得定义 Protocol / ABC：{违规}"
