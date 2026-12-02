"""UUIDv7 生成工具的单元测试。

覆盖：版本位、返回类型、唯一性、单调性（ADR-0015 / ADR-0022 D5）。
"""

from __future__ import annotations

import uuid

import pytest

from enterprise_agent.shared.utils.ids import new_uuid7

pytestmark = pytest.mark.unit


def test_生成的是第七版本UUID() -> None:
    """版本位必须是 7 —— 这是 UUIDv7 的定义。"""
    标识 = new_uuid7()

    assert 标识.version == 7


def test_返回标准库UUID类型() -> None:
    """返回标准库 ``uuid.UUID``，调用方不依赖第三方库的类型。"""
    标识 = new_uuid7()

    assert isinstance(标识, uuid.UUID)


def test_多次生成互不重复() -> None:
    """随机部分保证唯一 —— 主键冲突会直接写坏业务数据。"""
    标识集合 = {new_uuid7() for _ in range(1000)}

    assert len(标识集合) == 1000


def test_生成顺序与ID顺序一致() -> None:
    """同一毫秒内连续生成也严格递增 —— ID 顺序即创建顺序。

    UUIDv7 的高位是毫秒时间戳；``uuid6`` 在同毫秒内会递增内部时间戳，
    保证「后生成的 ID 一定更大」，Runtime 的事件排序与审计顺序依赖这一点。
    """
    标识序列 = [new_uuid7() for _ in range(100)]

    assert 标识序列 == sorted(标识序列)
    assert len(set(标识序列)) == len(标识序列)
