"""消息契约的单元测试（Phase 2.0b · 切片 B · EA-2B0-T01）。

覆盖票面要求的三组断言：

1. **契约外的形状一律拒绝** —— 缺字段 / 多字段（``extra``）/
   版本字段缺失 → 明确失败；
2. **往返一致** —— ``model_dump_json()`` → 反序列化 → 等价；
3. **枚举取值清单逐字、含顺序固定** —— 后续 CHECK 约束以它为源，
   清单漂移必须立刻可见。

另加一条**边界断言**：契约模块**零** ``runtime/ports/`` 依赖 ——
契约是 Runtime **内部**形状，对外通道另有其物（``runtime/ports/``）。
"""

from __future__ import annotations

import ast
import json
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

from enterprise_agent.runtime.messaging.contracts import (
    OutboxEventType,
    TaskDispatchMessage,
    TaskRecoveryRequestedMessage,
    parse_task_dispatch,
    parse_task_recovery_request,
)

pytestmark = [pytest.mark.unit, pytest.mark.contract]


def _消息(**覆盖: object) -> TaskDispatchMessage:
    """造一条合法消息（各字段可覆盖）。"""
    字段: dict[str, object] = {
        "event_id": uuid.uuid4(),
        "tenant_id": uuid.uuid4(),
        "task_id": uuid.uuid4(),
        "session_id": uuid.uuid4(),
    }
    字段.update(覆盖)
    return TaskDispatchMessage(**字段)  # type: ignore[arg-type]


# --------------------------------------------------------------------------------------
# 枚举
# --------------------------------------------------------------------------------------


def test_枚举取值清单逐字含顺序固定() -> None:
    """枚举取值清单**逐字、含顺序**固定 —— DDL 的 CHECK 以它为源。

    **Phase 2.0d 切片 D 扩了一个成员** —— 恢复请求事件类型
    （ADR-0044）。新成员**追加到末尾**：插在中间会让既有库的 CHECK
    取值清单顺序与枚举漂移，一致性守卫立刻变红。
    """
    assert [成员.value for 成员 in OutboxEventType] == [
        "TASK_CREATED",
        "TASK_RECOVERY_REQUESTED",
    ]


def test_枚举成员值与名称一致() -> None:
    """成员**值**与名称一致 —— 值直接进 DDL 的 CHECK 取值清单。"""
    assert OutboxEventType.TASK_CREATED.value == "TASK_CREATED"
    assert OutboxEventType.TASK_RECOVERY_REQUESTED.value == "TASK_RECOVERY_REQUESTED"


# --------------------------------------------------------------------------------------
# 模型约束
# --------------------------------------------------------------------------------------


def test_模型是冻结的且禁止多余字段() -> None:
    """``frozen=True`` + ``extra="forbid"`` —— 票面硬要求。"""
    配置 = TaskDispatchMessage.model_config

    assert 配置["frozen"] is True
    assert 配置["extra"] == "forbid"


def test_缺字段明确失败() -> None:
    """缺必填字段 → 明确失败，不静默填默认值。"""
    with pytest.raises(ValidationError) as 异常:
        TaskDispatchMessage(event_id=uuid.uuid4())  # type: ignore[call-arg]

    报错字段 = {条目["loc"][0] for 条目 in 异常.value.errors()}
    assert {"tenant_id", "task_id", "session_id"} <= 报错字段


def test_多字段明确失败() -> None:
    """契约外的字段 → 明确失败（``extra="forbid"``）。"""
    with pytest.raises(ValidationError) as 异常:
        _消息(拼错的字段="x")

    assert any(
        条目["type"] == "extra_forbidden" for 条目 in 异常.value.errors()
    )


def test_消息不可变() -> None:
    """契约对象不可变 —— 谁改的无从追溯。"""
    消息 = _消息()

    with pytest.raises(ValidationError):
        消息.attempt = 2  # type: ignore[misc]


# --------------------------------------------------------------------------------------
# 序列化 / 反序列化
# --------------------------------------------------------------------------------------


def test_序列化反序列化往返一致() -> None:
    """``model_dump_json()`` → 反序列化 → 与原对象等价。"""
    消息 = _消息(attempt=3)

    还原 = parse_task_dispatch(消息.model_dump_json())

    assert 还原 == 消息


def test_序列化结果含全部字段() -> None:
    """序列化结果**含全部字段**（含默认值）—— 版本号必须随载荷走。"""
    载荷 = _消息().model_dump_json()

    assert "message_version" in 载荷
    assert '"attempt":1' in 载荷.replace(" ", "")


def test_反序列化缺版本字段明确失败() -> None:
    """载荷**自带版本号**是跨进程契约 —— 缺失即失败，不按默认值蒙混。"""
    载荷 = _消息().model_dump_json()
    无版本 = _去掉字段(载荷, "message_version")

    with pytest.raises(ValidationError) as 异常:
        parse_task_dispatch(无版本)

    assert any(
        条目["loc"] == ("message_version",) for 条目 in 异常.value.errors()
    )


def test_反序列化缺必填字段明确失败() -> None:
    """载荷缺必填字段 → 明确失败。"""
    载荷 = _消息().model_dump_json()
    无租户 = _去掉字段(载荷, "tenant_id")

    with pytest.raises(ValidationError) as 异常:
        parse_task_dispatch(无租户)

    assert any(条目["loc"] == ("tenant_id",) for 条目 in 异常.value.errors())


def test_反序列化多字段明确失败() -> None:
    """载荷多带字段 → 明确失败。"""
    载荷 = _消息().model_dump_json()
    多字段 = 载荷[:-1] + ',"拼错的字段":"x"}'

    with pytest.raises(ValidationError) as 异常:
        parse_task_dispatch(多字段)

    assert any(
        条目["type"] == "extra_forbidden" for 条目 in 异常.value.errors()
    )


def test_反序列化非法JSON明确失败() -> None:
    """载荷不是合法 JSON → 明确失败（不返回半个对象）。"""
    with pytest.raises(ValidationError):
        parse_task_dispatch("这不是 JSON")


def test_反序列化非对象载荷明确失败() -> None:
    """载荷是 JSON 数组而非对象 → 明确失败。"""
    with pytest.raises(ValidationError):
        parse_task_dispatch("[1, 2, 3]")


def _去掉字段(载荷: str, 字段名: str) -> str:
    """从 JSON 载荷里去掉一个顶层字段（返回重新序列化后的文本）。"""
    import json

    数据 = json.loads(载荷)
    数据.pop(字段名, None)
    return json.dumps(数据, ensure_ascii=False)


# --------------------------------------------------------------------------------------
# 边界：契约不得依赖 Ports
# --------------------------------------------------------------------------------------


def test_契约模块零Ports依赖() -> None:
    """契约是 Runtime **内部**形状 —— 不得 import ``runtime/ports/``。"""
    路径 = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "enterprise_agent"
        / "runtime"
        / "messaging"
        / "contracts.py"
    )
    树 = ast.parse(路径.read_text(encoding="utf-8"))

    导入 = [
        节点
        for 节点 in ast.walk(树)
        if isinstance(节点, ast.Import | ast.ImportFrom)
    ]
    模块名: list[str] = []
    for 节点 in 导入:
        if isinstance(节点, ast.Import):
            模块名.extend(别名.name for 别名 in 节点.names)
        else:
            assert 节点.module is not None
            模块名.append(节点.module)

    assert not any("runtime.ports" in 名称 for 名称 in 模块名), 模块名


# --------------------------------------------------------------------------------------
# 恢复请求契约（Phase 2.0d 切片 D · EA-2D0-T03）
# --------------------------------------------------------------------------------------


def _恢复请求(**覆盖: object) -> TaskRecoveryRequestedMessage:
    """造一条合法恢复请求（各字段可覆盖）。"""
    字段: dict[str, object] = {
        "event_id": uuid.uuid4(),
        "tenant_id": uuid.uuid4(),
        "task_id": uuid.uuid4(),
        "session_id": uuid.uuid4(),
    }
    字段.update(覆盖)
    return TaskRecoveryRequestedMessage(**字段)  # type: ignore[arg-type]


def test_恢复请求与派发消息字段集合同构() -> None:
    """两个契约的**字段集合完全相同** —— 消费端可共用同一套解码纪律。

    **语义不同但形状同构** —— 这是「与派发消息同构」这条裁定的可执行形式。
    """
    assert set(TaskRecoveryRequestedMessage.model_fields) == set(
        TaskDispatchMessage.model_fields
    )


def test_恢复请求模型是冻结的且禁止多余字段() -> None:
    """``frozen=True`` + ``extra="forbid"`` —— 与派发消息同一纪律。"""
    配置 = TaskRecoveryRequestedMessage.model_config

    assert 配置["frozen"] is True
    assert 配置["extra"] == "forbid"


def test_恢复请求往返一致() -> None:
    """``model_dump_json()`` → 解析 → 等价。"""
    消息 = _恢复请求(attempt=3)

    解析后 = parse_task_recovery_request(消息.model_dump_json())

    assert 解析后 == 消息


def test_恢复请求的attempt是被恢复的那次() -> None:
    """``attempt`` 语义 = **被恢复的那个** Run 的 attempt（不是新 attempt）。"""
    消息 = _恢复请求(attempt=3)

    assert 消息.attempt == 3
    assert parse_task_recovery_request(消息.model_dump_json()).attempt == 3


def test_恢复请求缺字段明确失败() -> None:
    """缺必填字段 → 明确失败（不宽容解析）。"""
    with pytest.raises(ValidationError):
        TaskRecoveryRequestedMessage(event_id=uuid.uuid4())  # type: ignore[call-arg]


def test_恢复请求多字段明确失败() -> None:
    """多余字段 → 明确失败。"""
    with pytest.raises(ValidationError):
        TaskRecoveryRequestedMessage(
            event_id=uuid.uuid4(),
            tenant_id=uuid.uuid4(),
            task_id=uuid.uuid4(),
            session_id=uuid.uuid4(),
            额外字段="不允许",  # type: ignore[call-arg]
        )


def test_恢复请求反序列化缺版本字段明确失败() -> None:
    """**跨进程载荷必须自带版本号** —— 缺失即失败。

    与派发消息**同一纪律**（缺 ``message_version`` 按 ``missing`` 报错）。
    """
    载荷 = json.dumps(
        {
            "event_id": str(uuid.uuid4()),
            "tenant_id": str(uuid.uuid4()),
            "task_id": str(uuid.uuid4()),
            "session_id": str(uuid.uuid4()),
            "attempt": 1,
        }
    )

    with pytest.raises(ValidationError):
        parse_task_recovery_request(载荷)


def test_恢复请求反序列化非法JSON明确失败() -> None:
    """载荷不是合法 JSON → 明确失败。"""
    with pytest.raises(ValidationError):
        parse_task_recovery_request("不是 JSON")


def test_恢复请求反序列化非对象载荷明确失败() -> None:
    """载荷是 JSON 但不是对象 → 明确失败。"""
    with pytest.raises(ValidationError):
        parse_task_recovery_request("[1, 2, 3]")
