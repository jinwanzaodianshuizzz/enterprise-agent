"""``Idempotency-Key`` 解析件的单元测试（Phase 2.0e · EA-2E0-T03 · 规格 §8.3）。

**测什么** —— 解析规则的全部分支（ADR-0038 D1 ~ D5）：

* 缺失 / 空串 / 纯空白 → ``None``（**不去重**）；
* 合法 UUID → 解析成功；
* 非法格式 / 超长 → **400 ``VALIDATION_ERROR``**；
* **零内容派生**、**零上下文写入**（源码级断言）。
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path

import pytest

from enterprise_agent.application.api.exceptions import (
    ValidationError,
    status_for_exception,
)
from enterprise_agent.application.api.idempotency import (
    MAX_IDEMPOTENCY_KEY_LENGTH,
    parse_idempotency_key,
)

pytestmark = pytest.mark.unit

#: 被测模块的源码路径。
模块路径 = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "enterprise_agent"
    / "application"
    / "api"
    / "idempotency.py"
)


# --------------------------------------------------------------------------------------
# 缺失 / 空白
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("原始值", [None, "", "   ", "\t\n"])
def test_缺失或空白返回None(原始值: str | None) -> None:
    """缺失 / 空串 / 纯空白 → ``None``（**不去重**）。"""
    assert parse_idempotency_key(原始值) is None


# --------------------------------------------------------------------------------------
# 合法 UUID
# --------------------------------------------------------------------------------------


def test_合法UUID解析成功() -> None:
    """标准形态（小写 + 连字符）→ 解析成功。"""
    键 = uuid.uuid4()
    assert parse_idempotency_key(str(键)) == 键


def test_大写UUID解析成功() -> None:
    """**大写**形态同样合法 —— UUID 的十六进制字母大小写等价。"""
    键 = uuid.UUID("0195A6C1-0000-7000-8000-000000000001")
    assert parse_idempotency_key(str(键).upper()) == 键


# --------------------------------------------------------------------------------------
# 非法格式
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "原始值",
    ["abc", "12345", "0195 0195-0000-7000-8000-000000000001", "不是UUID"],
)
def test_非法格式抛校验异常(原始值: str) -> None:
    """非法格式 → :class:`ValidationError`。"""
    with pytest.raises(ValidationError) as 捕获:
        parse_idempotency_key(原始值)
    assert 捕获.value.details == {"reason": "invalid_idempotency_key"}


# --------------------------------------------------------------------------------------
# 长度
# --------------------------------------------------------------------------------------


def test_超长抛校验异常() -> None:
    """长度 65 → :class:`ValidationError`（ADR-0038 D4 限长 64）。"""
    with pytest.raises(ValidationError):
        parse_idempotency_key("a" * (MAX_IDEMPOTENCY_KEY_LENGTH + 1))


def test_长度正好64但非UUID按格式抛错() -> None:
    """长度 64 → **长度检查放行**，随后因格式非法抛错。"""
    with pytest.raises(ValidationError):
        parse_idempotency_key("a" * MAX_IDEMPOTENCY_KEY_LENGTH)


# --------------------------------------------------------------------------------------
# HTTP 契约
# --------------------------------------------------------------------------------------


def test_非法输入产出400与VALIDATION_ERROR() -> None:
    """非法输入经接入层异常翻译后 → **400** / ``VALIDATION_ERROR``。"""
    with pytest.raises(ValidationError) as 捕获:
        parse_idempotency_key("abc")
    异常 = 捕获.value
    assert 异常.code == "VALIDATION_ERROR"
    assert status_for_exception(异常) == 400


# --------------------------------------------------------------------------------------
# 源码级纪律
# --------------------------------------------------------------------------------------


def _导入的模块名() -> list[str]:
    """取出模块里的**全部**导入目标。"""
    源码 = ast.parse(模块路径.read_text(encoding="utf-8"))
    名字列表: list[str] = []
    for 节点 in ast.walk(源码):
        if isinstance(节点, ast.Import):
            名字列表.extend(别名.name for 别名 in 节点.names)
        elif isinstance(节点, ast.ImportFrom) and 节点.module:
            名字列表.append(节点.module)
    return 名字列表


def test_不导入上下文类型() -> None:
    """解析件**不 import** ``ExecutionContext`` / ``RequestContext``。

    幂等键是端点的局部控制参数 —— 一旦进了上下文，
    ``CLAUDE.md`` §5.9 显式固定的字段集就会漂移。
    """
    违例 = [
        名字
        for 名字 in _导入的模块名()
        if "execution_context" in 名字 or "request_context" in 名字
    ]
    assert 违例 == [], f"解析件出现了上下文类型的导入：{违例}"


def test_不导入Runtime层() -> None:
    """解析件**不 import** ``runtime.*`` —— HTTP 头解析属接入层。"""
    违例 = [名字 for 名字 in _导入的模块名() if 名字.startswith("enterprise_agent.runtime")]
    assert 违例 == [], f"解析件出现了 Runtime 层的导入：{违例}"


def test_不出现内容派生() -> None:
    """**零内容派生** —— 源码里没有对 ``query`` 的哈希。

    ADR-0038 D1：服务端**不**拿 ``query`` 的哈希当键 ——
    那会让「同一句话的两次合法提交」被误判为重复。
    """
    源码 = 模块路径.read_text(encoding="utf-8")
    违例 = [词 for 词 in ("sha256", "md5", "hashlib", "blake2") if 词 in 源码]
    assert 违例 == [], f"解析件出现了内容派生的痕迹：{违例}"
