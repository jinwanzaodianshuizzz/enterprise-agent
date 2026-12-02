"""标识符生成工具。

**为什么需要**：Python 3.11 的标准库 ``uuid`` **没有** ``uuid.uuid7()``
（UUIDv7 规范于 2024 年定稿，标准库在 3.14 才引入）。本工程的主键统一使用
UUIDv7（ADR-0015），因此引入第三方库 ``uuid6`` 补齐这一能力。

**为什么放在 shared**：主键生成会被 Runtime（Task / Run / Event）、
Integration（外部系统主键映射）与 Application（对外暴露 ID）多层共同使用，
属于跨层通用工具。

**只提供生成，不提供校验与解析** —— 解析用标准库 ``uuid.UUID`` 即可。
"""

from __future__ import annotations

import uuid

import uuid6


def new_uuid7() -> uuid.UUID:
    """生成一个 UUIDv7 标识符。

    UUIDv7 的前 48 位是 Unix 毫秒时间戳，因此**按生成顺序天然有序**：
    数据库主键索引上的插入是追加而非随机页分裂，且可以直接用 ID 排序还原
    创建顺序（Runtime 的事件排序、审计顺序都依赖这一点）。

    ``uuid6`` 库在同一毫秒内连续调用时会递增内部时间戳，
    保证同一进程内生成顺序与 ID 顺序**严格一致**（单调）。

    返回标准库 ``uuid.UUID``（``uuid6.UUID`` 是其子类），
    调用方无需依赖第三方库的类型。
    """
    return uuid6.uuid7()


__all__ = ["new_uuid7"]
