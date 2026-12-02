"""3.7 破坏性重置脚本测试：``scripts/dev_reset_db.sql``。

``init_db.sql`` 是幂等入口，``dev_reset_db.sql`` 是开发期破坏性重置，两者分离
（ADR-0015 默认项 8）。本文件锁定重置脚本的行为边界：

* 重置后 5 个 Schema 与 41 张表重建完成，结构与初始化入口**一致**；
* 重置前写入的业务数据**被清空**（这正是「破坏性」的含义）；
* 重置**不影响**业务 Schema 之外的对象（如 Checkpointer 所在 Schema、`public`）；
* 目标库是 ``postgres`` / ``template1`` 时**被脚本守卫拒绝**，
  ``template0`` 则根本不允许建立连接 —— 避免误伤管理库与模板库；
* 重置脚本同样用 ``\\ir`` 引入版本化脚本，不依赖当前工作目录。

**安全边界**：所有破坏性操作都只发生在本套件自己创建的 ``ea_test_<随机>`` 临时库上；
针对受保护库名的守卫用例一律用 ``psql -1``（单事务）执行 —— 即使守卫失效，
``DROP SCHEMA`` 也会随事务回滚，不会污染管理库。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import psycopg
import pytest

from . import catalog
from .conftest import ADMIN_DATABASE_URL, _url_for_database, run_psql
from .design_spec import load_design_spec
from .paths import BUSINESS_SCHEMAS, DEV_RESET_SQL, INIT_SQL

pytestmark = [pytest.mark.integration, pytest.mark.database]

SPEC = load_design_spec()
EXPECTED_TABLE_COUNT = 41

#: dev_reset_db.sql 明确拒绝执行、且**允许连接**的目标库
PROTECTED_DATABASES = ("postgres", "template1")


def _table_names(url: str) -> set[str]:
    with psycopg.connect(url) as connection:
        return catalog.list_tables(connection)


def test_重置后结构与初始化入口一致(create_database, psql_binary: str) -> None:
    """重置后的库结构必须与「直接初始化」得到的库结构完全一样。"""
    _, url = create_database()
    assert run_psql(url, INIT_SQL, psql=psql_binary).returncode == 0

    result = run_psql(url, DEV_RESET_SQL, psql=psql_binary)
    assert result.returncode == 0, f"重置失败：\n{result.stdout}\n{result.stderr}"

    with psycopg.connect(url) as connection:
        schemas = catalog.list_schemas(connection)
    assert schemas == set(BUSINESS_SCHEMAS)
    assert _table_names(url) == set(SPEC.created_tables)
    assert len(_table_names(url)) == EXPECTED_TABLE_COUNT


def test_重置清空业务数据(create_database, psql_binary: str) -> None:
    """重置是**破坏性**的：重置前写入的数据必须消失。"""
    _, url = create_database()
    assert run_psql(url, INIT_SQL, psql=psql_binary).returncode == 0

    with psycopg.connect(url, autocommit=True) as connection:
        connection.execute(
            "INSERT INTO iam.tenant (id, code, name, status) "
            "VALUES (gen_random_uuid(), 'TO_BE_WIPED', '将被清空的租户', 'ACTIVE')"
        )
        before = catalog.fetch_scalar(connection, "SELECT count(*) FROM iam.tenant")
    assert before == 1

    assert run_psql(url, DEV_RESET_SQL, psql=psql_binary).returncode == 0

    with psycopg.connect(url) as connection:
        after = catalog.fetch_scalar(connection, "SELECT count(*) FROM iam.tenant")
    assert after == 0, "破坏性重置没有清空既有数据"


def test_重置不影响业务schema之外的对象(create_database, psql_binary: str) -> None:
    """重置只 DROP 5 个业务 Schema；Checkpointer 等外部对象不在射程内。"""
    _, url = create_database()
    assert run_psql(url, INIT_SQL, psql=psql_binary).returncode == 0

    with psycopg.connect(url, autocommit=True) as connection:
        # 模拟 LangGraph Checkpointer 自行管理的 Schema —— 本仓库不建不改，
        # 重置脚本也不应碰到它（ADR-0015 默认项 9）。
        connection.execute("CREATE SCHEMA IF NOT EXISTS checkpoint")
        connection.execute("CREATE TABLE IF NOT EXISTS checkpoint.checkpoints (id int)")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS public.out_of_scope (id int)"
        )
        connection.execute("INSERT INTO public.out_of_scope (id) VALUES (1)")

    assert run_psql(url, DEV_RESET_SQL, psql=psql_binary).returncode == 0

    with psycopg.connect(url) as connection:
        checkpoint_exists = catalog.fetch_scalar(
            connection,
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'checkpoint' AND table_name = 'checkpoints'",
        )
        public_rows = catalog.fetch_scalar(connection, "SELECT count(*) FROM public.out_of_scope")

    assert checkpoint_exists == 1, "重置误删了业务 Schema 之外的表"
    assert public_rows == 1, "重置误删了 public Schema 的对象"


@pytest.mark.parametrize("database", PROTECTED_DATABASES)
def test_重置拒绝在受保护库上执行(
    psql_binary: str, database: str, destructive_allowed: bool
) -> None:
    """``postgres`` / ``template1`` 上必须被脚本守卫拒绝。

    用 ``psql -1``（单事务）：即使守卫失效，``DROP SCHEMA`` 也会随事务回滚。

    这两条用例把破坏性脚本指向管理库自身的 ``postgres`` / ``template1`` ——
    在**非本机**实例上必须先取得 ``EA_TEST_ALLOW_DESTRUCTIVE=1`` 授权。
    """
    if not destructive_allowed:
        pytest.skip("未授权在非本机实例上执行破坏性脚本（需 EA_TEST_ALLOW_DESTRUCTIVE=1）")
    url = _url_for_database(ADMIN_DATABASE_URL, database)
    result = run_psql(url, DEV_RESET_SQL, psql=psql_binary, single_transaction=True)
    assert result.returncode != 0, f"在 {database} 上执行破坏性重置本应失败"
    assert "拒绝" in result.stderr, f"报错信息没有说明拒绝原因：\n{result.stderr}"


def test_重置在template0上无法连接(psql_binary: str, destructive_allowed: bool) -> None:
    """``template0`` 根本不允许建立连接 —— 比脚本守卫更靠前的一道保护。"""
    if not destructive_allowed:
        pytest.skip("未授权在非本机实例上执行破坏性脚本（需 EA_TEST_ALLOW_DESTRUCTIVE=1）")
    url = _url_for_database(ADMIN_DATABASE_URL, "template0")
    result = run_psql(url, DEV_RESET_SQL, psql=psql_binary, single_transaction=True)
    assert result.returncode != 0
    assert "not currently accepting connections" in result.stderr, (
        f"报错信息不符合预期：\n{result.stderr}"
    )


def test_重置脚本不依赖当前工作目录(create_database, psql_binary: str) -> None:
    """重置脚本用 ``\\ir``（相对**脚本自身目录**）引入版本化脚本。

    不能退化成 ``\\i``（相对当前工作目录），否则换个目录执行就会找不到脚本。
    """
    _, url = create_database()
    assert run_psql(url, INIT_SQL, psql=psql_binary).returncode == 0

    with tempfile.TemporaryDirectory() as tmp:
        result = run_psql(url, DEV_RESET_SQL, cwd=Path(tmp), psql=psql_binary)

    assert result.returncode == 0, f"换个工作目录执行就失败了：\n{result.stdout}\n{result.stderr}"
    assert len(_table_names(url)) == EXPECTED_TABLE_COUNT
