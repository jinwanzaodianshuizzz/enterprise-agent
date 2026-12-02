"""3.6 初始化流程测试：``scripts/init_db.sql`` 入口脚本可重复、可定位。

校验内容：

* 在**全新的空库**上执行 ``init_db.sql`` 成功，初始化后结构完整（5 Schema + 41 表）；
* ``init_db.sql`` 的 psql ``\\ir`` 引入机制正常工作（版本化脚本真的被执行了）；
* 初始化**幂等**：重复执行不报错、不改变结构；
* 初始化**非破坏性**：已有数据不会被清空（不会对有数据的库做重置）；
* 初始化失败时能明确定位（模板库被拒绝 / 版本化脚本出错时报出文件与行号）；
* ``init_db.sql`` 不创建 ``app.skill_definition``，也不创建 LangGraph Checkpointer 的表。

所有用例都在**临时库**或 ``psql -1`` 单事务里进行，绝不在开发库上做重置。
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import psycopg
import pytest

from . import catalog
from .conftest import run_psql
from .design_spec import load_design_spec
from .paths import BUSINESS_SCHEMAS, INIT_SQL, REPO_ROOT, VERSIONED_SQL_DIR

pytestmark = [pytest.mark.integration, pytest.mark.database]

SPEC = load_design_spec()
EXPECTED_TABLE_COUNT = 41


def _count_objects(url: str) -> tuple[set[str], set[str]]:
    with psycopg.connect(url) as connection:
        schemas = catalog.list_schemas(connection)
        tables = catalog.list_tables(connection)
    return schemas, tables


def test_空库初始化成功且结构完整(create_database, psql_binary: str) -> None:
    """全新空库执行 init_db.sql → 成功；随后 5 个 Schema + 41 张表齐全。"""
    _, url = create_database()
    result = run_psql(url, INIT_SQL, psql=psql_binary)
    assert result.returncode == 0, f"初始化失败：\n{result.stdout}\n{result.stderr}"

    schemas, tables = _count_objects(url)
    assert schemas == set(BUSINESS_SCHEMAS)
    assert len(tables) == EXPECTED_TABLE_COUNT
    assert tables == set(SPEC.created_tables)


def test_版本化脚本通过psql引入机制被执行(create_database, psql_binary: str) -> None:
    """``\\ir`` 是 psql 元命令：必须由 psql 执行，引入的版本化脚本要真的建出表。"""
    _, url = create_database()
    result = run_psql(url, INIT_SQL, psql=psql_binary)
    assert result.returncode == 0
    assert "引入版本化脚本" in result.stdout

    _, tables = _count_objects(url)
    assert tables, "版本化脚本未被引入，表没有被创建"


def test_初始化幂等(create_database, psql_binary: str) -> None:
    """重复执行 init_db.sql 不报错，结构保持一致。"""
    _, url = create_database()
    first = run_psql(url, INIT_SQL, psql=psql_binary)
    assert first.returncode == 0, first.stderr

    schemas_before, tables_before = _count_objects(url)

    second = run_psql(url, INIT_SQL, psql=psql_binary)
    assert second.returncode == 0, f"重复初始化失败：\n{second.stdout}\n{second.stderr}"

    schemas_after, tables_after = _count_objects(url)
    assert schemas_after == schemas_before
    assert tables_after == tables_before


def test_初始化不会清空已有数据(create_database, psql_binary: str) -> None:
    """init_db.sql 是幂等入口而非破坏性重置 —— 已有数据必须原样保留。"""
    _, url = create_database()
    assert run_psql(url, INIT_SQL, psql=psql_binary).returncode == 0

    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute(
            "INSERT INTO iam.tenant (id, code, name, status) "
            "VALUES (gen_random_uuid(), 'KEEP_ME', '保留的租户', 'ACTIVE')"
        )
        before = catalog.fetch_scalar(connection, "SELECT count(*) FROM iam.tenant")

    assert run_psql(url, INIT_SQL, psql=psql_binary).returncode == 0

    with psycopg.connect(url, autocommit=True) as connection:
        after = catalog.fetch_scalar(connection, "SELECT count(*) FROM iam.tenant")
        kept = catalog.fetch_scalar(
            connection, "SELECT count(*) FROM iam.tenant WHERE code = 'KEEP_ME'"
        )
    assert after == before == 1
    assert kept == 1


def test_模板库上初始化被拒绝(psql_binary: str) -> None:
    """template1 不是可用目标库：初始化必须被拒绝并给出明确原因。

    用 ``psql -1``（单事务）执行：即使守卫失效，DDL 也会随事务回滚，
    不会污染模板库。
    """
    from .conftest import ADMIN_DATABASE_URL, _url_for_database

    url = _url_for_database(ADMIN_DATABASE_URL, "template1")
    result = run_psql(url, INIT_SQL, psql=psql_binary, single_transaction=True)
    assert result.returncode != 0, "在模板库上初始化本应失败"
    assert "模板库" in result.stderr, f"报错信息没有指出模板库：\n{result.stderr}"


def test_初始化脚本不依赖当前工作目录(create_database, psql_binary: str) -> None:
    """入口脚本用 ``\\ir``（相对**脚本自身目录**）引入版本化脚本。

    因此从任意工作目录执行都能正确定位版本化脚本 —— 不能退化成 ``\\i``
    （相对当前工作目录），否则换个目录执行就会找不到脚本。
    """
    _, url = create_database()

    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        result = run_psql(url, INIT_SQL, cwd=workdir, psql=psql_binary)

    assert result.returncode == 0, f"换个工作目录执行就失败了：\n{result.stdout}\n{result.stderr}"

    _, tables = _count_objects(url)
    assert len(tables) == EXPECTED_TABLE_COUNT


def test_版本化脚本出错时初始化失败且可定位(create_database, psql_binary: str) -> None:
    """版本化脚本里的一处语法错误 → 初始化整体失败，错误信息指明文件与行号。"""
    _, url = create_database()

    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        shutil.copytree(REPO_ROOT / "scripts", workdir / "scripts")
        broken = workdir / "scripts" / "sql" / "V0001__initial_schema.sql"
        original = broken.read_text(encoding="utf-8")
        broken.write_text(
            original + "\nCREATE TABLE this_is_broken (;\n",
            encoding="utf-8",
        )
        result = run_psql(url, workdir / "scripts" / "init_db.sql", cwd=workdir, psql=psql_binary)

    assert result.returncode != 0, "含语法错误的版本化脚本本应导致初始化失败"
    assert "this_is_broken" in result.stderr, f"错误信息没有定位到出错的表：\n{result.stderr}"
    assert "V0001__initial_schema.sql" in result.stderr, (
        f"错误信息没有定位到出错的脚本文件：\n{result.stderr}"
    )


def test_初始化不创建延期的skill_definition表(create_database, psql_binary: str) -> None:
    """``app.skill_definition`` 有意缺省（ADR-0017 六），初始化脚本不得预建。"""
    _, url = create_database()
    assert run_psql(url, INIT_SQL, psql=psql_binary).returncode == 0
    _, tables = _count_objects(url)
    assert "app.skill_definition" not in tables


def test_初始化不创建checkpointer的表(create_database, psql_binary: str) -> None:
    """LangGraph Checkpointer 的表由其自身创建，本仓库不建不改（ADR-0015 默认项 9）。"""
    _, url = create_database()
    assert run_psql(url, INIT_SQL, psql=psql_binary).returncode == 0

    with psycopg.connect(url) as connection:
        rows = connection.execute(
            """
            SELECT n.nspname, c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind = 'r'
              AND n.nspname NOT IN ('iam', 'app', 'runtime', 'approval', 'knowledge',
                                    'pg_catalog', 'information_schema')
              AND n.nspname NOT LIKE 'pg_toast%%'
              AND n.nspname NOT LIKE 'pg_temp%%'
            """
        ).fetchall()
    assert rows == [], f"出现了业务 Schema 之外的表：{rows}"


def test_版本化脚本目录仅含已登记的脚本() -> None:
    """版本化脚本目录里的每个脚本都必须在 init_db.sql 里被引入（否则会漏建）。"""
    init_text = INIT_SQL.read_text(encoding="utf-8")
    scripts = sorted(path.name for path in VERSIONED_SQL_DIR.glob("V*.sql"))
    assert scripts, "版本化脚本目录为空"
    for name in scripts:
        assert name in init_text, f"{name} 未在 init_db.sql 中被引入"
