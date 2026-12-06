"""离线 DDL 解析器的单元测试（Phase 2.0 前置 · 票据 EA-2P0-T01）。

**为什么要有这个文件** —— 解析器是 ORM ↔ DDL 一致性守卫的**事实来源**；
它此前只认「单文件 + 只认 ``CREATE TABLE``」，版本化脚本一落地就
不认账（新增列会被守卫误判成「ORM 多出来的列」）。

覆盖：

1. **多版本按序** —— 全部 ``V*.sql`` 按版本号升序读取并逐个应用；
2. ``ALTER TABLE ... ADD COLUMN``（含 ``IF NOT EXISTS``）；
3. ``ALTER TABLE ... DROP COLUMN``（含 ``IF EXISTS``）——
   **连带摘掉引用该列的外键**；
4. ``ALTER TABLE ... ADD CONSTRAINT ... UNIQUE``；
5. ``ALTER TABLE ... DROP CONSTRAINT``；
6. **顺序敏感** —— 「先加后删」与「先删后加」结果不同；
7. 版本化脚本的**真实内容**解析结果（`V0001` + `V0002`）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from .._support.ddl import parse_ddl, 版本脚本列表

pytestmark = pytest.mark.unit

#: 一段最小的建表脚本 —— 解析器测试用它构造临时版本文件。
_建表脚本 = """
CREATE TABLE IF NOT EXISTS runtime.demo (
    id uuid NOT NULL,
    tenant_id uuid NOT NULL,
    run_id uuid NOT NULL,
    label text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT demo_pkey PRIMARY KEY (id),
    CONSTRAINT demo_run_id_fkey FOREIGN KEY (run_id)
        REFERENCES runtime.agent_run (id) ON DELETE RESTRICT
);
"""


def _写脚本(目录: Path, 名字: str, 内容: str) -> Path:
    """把一段 SQL 写进目录下的文件并返回路径。"""
    路径 = 目录 / 名字
    路径.write_text(内容, encoding="utf-8")
    return 路径


# --------------------------------------------------------------------------------------
# 版本脚本清单
# --------------------------------------------------------------------------------------


def test_默认读取全部版本脚本并按版本号升序() -> None:
    """默认解析**全部** ``V*.sql``，且顺序按版本号升序。"""
    路径们 = 版本脚本列表()

    assert 路径们, "scripts/sql/ 下必须有版本脚本"
    assert 路径们[0].name.startswith("V0001")
    版本号们 = [int(p.name[1:5]) for p in 路径们]
    assert 版本号们 == sorted(版本号们)


def test_指定单个脚本时只返回该脚本() -> None:
    """传入单个 ``Path`` ⇒ 只解析它（测试用的最小路径）。"""
    路径们 = 版本脚本列表(Path("/tmp/某个脚本.sql"))

    assert 路径们 == [Path("/tmp/某个脚本.sql")]


# --------------------------------------------------------------------------------------
# ALTER TABLE 解析
# --------------------------------------------------------------------------------------


def test_新增列被解析(tmp_path: Path) -> None:
    """``ADD COLUMN``（含 ``IF NOT EXISTS``）的列出现在解析结果里。"""
    路径 = _写脚本(tmp_path, "V0001__demo.sql", _建表脚本)
    加列 = _写脚本(
        tmp_path, "V0002__add.sql", "ALTER TABLE runtime.demo ADD COLUMN IF NOT EXISTS note text;\n"
    )

    表集合 = parse_ddl([路径, 加列])
    列名们 = {列.name for 列 in 表集合["runtime.demo"].columns}

    assert "note" in 列名们
    assert "run_id" in 列名们


def test_新增列的类型与可空性被解析(tmp_path: Path) -> None:
    """新增列的**类型**与**可空性**也要解析对 —— 守卫要比对这两项。"""
    路径 = _写脚本(tmp_path, "V0001__demo.sql", _建表脚本)
    加列 = _写脚本(
        tmp_path,
        "V0002__add.sql",
        "ALTER TABLE runtime.demo ADD COLUMN IF NOT EXISTS note text NOT NULL;\n",
    )

    表集合 = parse_ddl([路径, 加列])
    列们 = {列.name: 列 for 列 in 表集合["runtime.demo"].columns}

    assert 列们["note"].type_sql == "text"
    assert 列们["note"].nullable is False


def test_删除列连带摘掉引用它的外键(tmp_path: Path) -> None:
    """``DROP COLUMN`` ⇒ 该列消失，**引用它的外键也消失**。

    **为什么要连带摘掉** —— 删列时若外键还留着，解析结果里的外键指向
    一个不存在的列，一致性守卫会误报。
    """
    脚本 = (
        _建表脚本
        + "\nALTER TABLE runtime.demo DROP CONSTRAINT IF EXISTS demo_run_id_fkey;\n"
        + "ALTER TABLE runtime.demo DROP COLUMN IF EXISTS run_id;\n"
    )
    路径 = _写脚本(tmp_path, "V0001__demo.sql", 脚本)

    表集合 = parse_ddl(路径)
    表 = 表集合["runtime.demo"]

    assert "run_id" not in {列.name for 列 in 表.columns}
    assert 表.foreign_keys == ()


def test_删除列时连带摘掉外键即使没显式删约束(tmp_path: Path) -> None:
    """**不显式** ``DROP CONSTRAINT`` 也应摘掉外键 —— 解析结果不能指向不存在的列。"""
    脚本 = _建表脚本 + "\nALTER TABLE runtime.demo DROP COLUMN IF EXISTS run_id;\n"
    路径 = _写脚本(tmp_path, "V0001__demo.sql", 脚本)

    表集合 = parse_ddl(路径)
    表 = 表集合["runtime.demo"]

    assert "run_id" not in {列.name for 列 in 表.columns}
    assert 表.foreign_keys == ()


def test_新增唯一约束被解析(tmp_path: Path) -> None:
    """``ADD CONSTRAINT ... UNIQUE`` 进入唯一约束集合。"""
    脚本 = _建表脚本 + (
        "\nALTER TABLE runtime.demo "
        "ADD CONSTRAINT demo_tenant_id_label_key UNIQUE (tenant_id, label);\n"
    )
    路径 = _写脚本(tmp_path, "V0001__demo.sql", 脚本)

    表集合 = parse_ddl(路径)
    唯一们 = 表集合["runtime.demo"].uniques

    assert ("tenant_id", "label") in {唯一.columns for 唯一 in 唯一们}
    assert "demo_tenant_id_label_key" in {唯一.name for 唯一 in 唯一们}


def test_删除唯一约束生效(tmp_path: Path) -> None:
    """``DROP CONSTRAINT`` 会把该唯一约束从解析结果里摘掉。"""
    脚本 = (
        _建表脚本
        + "\nALTER TABLE runtime.demo "
        "ADD CONSTRAINT demo_tenant_id_label_key UNIQUE (tenant_id, label);\n"
        + "ALTER TABLE runtime.demo DROP CONSTRAINT IF EXISTS demo_tenant_id_label_key;\n"
    )
    路径 = _写脚本(tmp_path, "V0001__demo.sql", 脚本)

    表集合 = parse_ddl(路径)

    assert "demo_tenant_id_label_key" not in {
        唯一.name for 唯一 in 表集合["runtime.demo"].uniques
    }


# --------------------------------------------------------------------------------------
# 顺序敏感
# --------------------------------------------------------------------------------------


def test_多版本按序应用变更(tmp_path: Path) -> None:
    """**顺序必须生效** —— 「先加后删」与「先删后加」结果不同。

    这是「多版本按序」这条要求的**可执行证明**：若解析器把两个版本
    的文件顺序打乱（或只认最后一个文件），结果就会变。
    """
    建 = _写脚本(tmp_path, "V0001__demo.sql", _建表脚本)
    加 = _写脚本(
        tmp_path, "V0002__add.sql", "ALTER TABLE runtime.demo ADD COLUMN IF NOT EXISTS note text;\n"
    )

    # 先加后删 ⇒ 列被删掉。
    删 = _写脚本(
        tmp_path, "V0003__drop.sql", "ALTER TABLE runtime.demo DROP COLUMN IF EXISTS note;\n"
    )
    表集合 = parse_ddl([建, 加, 删])
    assert "note" not in {列.name for 列 in 表集合["runtime.demo"].columns}

    # 只到「加」为止 ⇒ 列在。
    表集合2 = parse_ddl([建, 加])
    assert "note" in {列.name for 列 in 表集合2["runtime.demo"].columns}


def test_版本号决定应用顺序而不是传入顺序(tmp_path: Path) -> None:
    """**版本号**决定顺序 —— 不是传入顺序。"""
    建 = _写脚本(tmp_path, "V0001__demo.sql", _建表脚本)
    加 = _写脚本(
        tmp_path, "V0002__add.sql", "ALTER TABLE runtime.demo ADD COLUMN IF NOT EXISTS note text;\n"
    )
    删 = _写脚本(
        tmp_path, "V0003__drop.sql", "ALTER TABLE runtime.demo DROP COLUMN IF EXISTS note;\n"
    )

    # **逆序传入** —— 结果必须与顺序传入一致（版本号说了算）。
    表集合 = parse_ddl([删, 加, 建])

    assert "note" not in {列.name for 列 in 表集合["runtime.demo"].columns}


# --------------------------------------------------------------------------------------
# 真实版本脚本
# --------------------------------------------------------------------------------------


def test_真实脚本解析出42张表() -> None:
    """``V0001`` + ``V0002`` 解析出 **42 张表**。"""
    表集合 = parse_ddl()

    assert len(表集合) == 42


def test_真实脚本解析出新增列与新表() -> None:
    """``V0002`` 的改动（新增列 + 新表 + 去列）都进了解析结果。"""
    表集合 = parse_ddl()

    assert "idempotency_key" in {
        列.name for 列 in 表集合["runtime.agent_task"].columns
    }
    assert "run_id" not in {
        列.name for 列 in 表集合["runtime.execution_checkpoint_ref"].columns
    }
    assert "runtime.execution_checkpoint_run_ref" in 表集合


def test_真实脚本的唯一约束被解析() -> None:
    """``V0002`` 新增的唯一约束进了解析结果。"""
    表集合 = parse_ddl()

    唯一们 = {
        (表名, 唯一.columns)
        for 表名, 表 in 表集合.items()
        for 唯一 in 表.uniques
    }
    assert ("runtime.agent_task", ("tenant_id", "idempotency_key")) in 唯一们
    assert (
        "runtime.execution_checkpoint_run_ref",
        ("checkpoint_ref_id", "run_id"),
    ) in 唯一们
