"""Runtime 领域异常的单元测试。

覆盖票据 EA-2A0-T02 / 规格 §9.5：

* 两个异常的 ``code`` / ``category`` / ``details`` 契约；
* ``ErrorCategory`` 成员数仍为 9（Runtime 异常**不得**新增分类）；
* 异常消息面向调用方安全 —— 不含堆栈、连接串、内部路径；
* ``runtime/errors.py`` 零 ``harness`` import。
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path

import pytest

from enterprise_agent.runtime.errors import (
    InvalidStateTransitionError,
    SessionLockedError,
)
from enterprise_agent.shared.enums import ErrorCategory
from enterprise_agent.shared.exceptions import EnterpriseAgentError

pytestmark = pytest.mark.unit

#: 异常实现文件的路径 —— 用于静态断言「零 harness import」。
错误模块路径 = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "enterprise_agent"
    / "runtime"
    / "errors.py"
)


def test_非法状态迁移异常的契约() -> None:
    """``code`` / ``category`` 与规格 §9.5 一致，诊断字段进 ``details``。"""
    异常 = InvalidStateTransitionError(
        from_status="QUEUED",
        to_status="RUNNING",
        entity_type="task",
    )

    assert isinstance(异常, EnterpriseAgentError)
    assert 异常.code == "INVALID_STATE_TRANSITION"
    assert 异常.category is ErrorCategory.VALIDATION_ERROR
    assert 异常.details == {
        "from_status": "QUEUED",
        "to_status": "RUNNING",
        "entity_type": "task",
    }


def test_非法状态迁移异常接受附加诊断信息() -> None:
    """附加诊断信息与必填字段合并，且必填字段不可被覆盖。"""
    异常 = InvalidStateTransitionError(
        from_status="SUCCEEDED",
        to_status="RUNNING",
        entity_type="run",
        details={"attempt": 2, "from_status": "被覆盖的值"},
    )

    assert 异常.details["attempt"] == 2
    assert 异常.details["from_status"] == "SUCCEEDED"
    assert 异常.details["to_status"] == "RUNNING"
    assert 异常.details["entity_type"] == "run"


def test_会话被锁异常的契约() -> None:
    """``code`` / ``category`` 与规格 §9.5 一致，诊断字段进 ``details``。"""
    会话标识 = uuid.uuid4()
    异常 = SessionLockedError(session_id=会话标识, holder="worker-1")

    assert isinstance(异常, EnterpriseAgentError)
    assert 异常.code == "SESSION_LOCKED"
    assert 异常.category is ErrorCategory.VALIDATION_ERROR
    assert 异常.details == {
        "session_id": str(会话标识),
        "holder": "worker-1",
    }


def test_会话被锁异常的持有者可空() -> None:
    """``holder`` 可空 —— 锁存在但持有者标识不可知时仍能构造。"""
    会话标识 = uuid.uuid4()
    异常 = SessionLockedError(session_id=会话标识)

    assert 异常.details["session_id"] == str(会话标识)
    assert 异常.details["holder"] is None


def test_错误分类枚举未新增成员() -> None:
    """``ErrorCategory`` 仍是 9 个值 —— 细分语义由 ``code`` 承载，不增分类。"""
    assert len(ErrorCategory) == 9
    assert {成员.value for 成员 in ErrorCategory} == {
        "VALIDATION_ERROR",
        "AUTHENTICATION_ERROR",
        "PERMISSION_DENIED",
        "APPROVAL_REQUIRED",
        "RESOURCE_NOT_FOUND",
        "RATE_LIMITED",
        "TIMEOUT",
        "UPSTREAM_ERROR",
        "INTERNAL_ERROR",
    }


def test_异常消息不含不安全信息() -> None:
    """消息面向调用方安全 —— 不含堆栈、连接串、内部路径。"""
    不安全片段 = (
        "Traceback",
        "postgres://",
        "postgresql://",
        "password=",
        "/Users/",
        "site-packages",
        ".py",
    )
    异常们 = (
        InvalidStateTransitionError(
            from_status="QUEUED",
            to_status="SUCCEEDED",
            entity_type="task",
        ),
        SessionLockedError(session_id=uuid.uuid4(), holder="worker-1"),
    )

    for 异常 in 异常们:
        for 片段 in 不安全片段:
            assert 片段 not in 异常.message, f"消息泄露了不安全片段：{片段}"


def test_运行时异常模块零_harness_import() -> None:
    """``runtime/errors.py`` 不得反向依赖上层 Harness。"""
    源码 = 错误模块路径.read_text(encoding="utf-8")
    树 = ast.parse(源码)

    违规: list[str] = []
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Import):
            模块名们 = [别名.name for 别名 in 节点.names]
        elif isinstance(节点, ast.ImportFrom):
            模块名们 = [节点.module or ""]
        else:
            continue
        for 模块名 in 模块名们:
            if 模块名.startswith("enterprise_agent.harness") or 模块名.startswith("harness"):
                违规.append(模块名)

    assert 违规 == [], f"runtime/errors.py 出现 harness import：{违规}"
