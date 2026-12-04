"""数据库集成测试夹具。

隔离策略（``enterprise-backend-testing`` SKILL §6.1）：

* **独立测试库**：整个会话在一个**新建的**临时数据库里跑，用完即删；
  绝不碰开发库，更不会对开发库执行重置。
* **逐用例回滚**：每个用例独占一个连接，用例通过后统一回滚，
  因此用例之间互不影响，也不依赖执行顺序。
* **失败留痕**：用例失败时**不回滚**，改为提交并保留该临时库，
  在会话结束时打印库名与清理命令 —— 绝不自动删除失败用例的现场。

安全护栏（防止误伤开发库 / 生产库）：

* 管理库连接默认**只允许指向本机**实例；指向远端必须显式设置
  ``EA_TEST_ALLOW_NONLOCAL_ADMIN=1``；
* 只有本机实例才允许执行破坏性脚本（``dev_reset_db.sql``）；
* 删除临时库前校验库名前缀 ``ea_test_`` **且**该库是本次会话自己创建的。

护栏的判定逻辑集中在 :mod:`tests.integration.database.safety`（纯函数，可单测），
本文件只负责把判定结果翻译成 pytest 的失败。
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlparse

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from ... import settings
from .design_spec import DesignSpec, load_design_spec
from .orm_fixtures import (  # noqa: F401 —— 作为夹具在此重新导出
    db_engine,
    db_session,
    standalone_session_factory,
)
from .paths import BUSINESS_SCHEMAS, INIT_SQL, REPO_ROOT
from .row_factory import RowFactory
from .safety import (
    SafetyViolationError,
    check_admin_target,
    check_database_name,
    check_destructive_allowed,
)

#: 测试用 PostgreSQL 的「管理库」连接串（用于 CREATE/DROP DATABASE）。
#: 默认指向 deploy/compose/compose.test.yaml 起的独立实例；
#: 需要换实例时用环境变量覆盖。读取入口见 ``tests/settings.py``。
ADMIN_DATABASE_URL = settings.ADMIN_DATABASE_URL

#: psql 客户端路径（init_db.sql 里的 \ir 是 psql 元命令，必须用 psql 跑）。
PSQL_BINARY = settings.PSQL_BINARY

#: 测试库名前缀 —— 只有带此前缀的库才允许被本套件删除。
DATABASE_PREFIX = "ea_test_"

#: 失败用例集合（由 pytest_runtest_makereport 填充）。
FAILED_TESTS: set[str] = set()

#: 因失败而被保留下来、未自动删除的临时库。
RETAINED_DATABASES: list[str] = []

#: 本次会话**实际创建过**的临时库名 —— 删除前的第二道白名单。
CREATED_DATABASES: set[str] = set()

#: 保留现场清单**是否已经汇总输出过**。
#:
#: 同一份清单可能被多个 ``pytest_sessionfinish`` 触达 —— 本模块作为插件
#: 会被 pytest 调用一次，``tests/integration/lifecycle/`` 的 conftest 也会
#: 显式调用一次（那边的失败用例同样会往本模块的清单里写）。
#: 重复打印同一份清单只会制造噪音，因此这里做**幂等保护**：整场会话只输出一次。
_保留现场已汇总 = False


# --------------------------------------------------------------------------------------
# 失败现场保留
# --------------------------------------------------------------------------------------


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):  # type: ignore[no-untyped-def]
    """记录失败用例，供夹具决定「保留现场」还是「回滚清理」。

    **setup 与 call 两个阶段都要记**：只在 ``call`` 阶段记录时，
    fixture 本身抛错（setup 失败）会导致用例被计为「通过清理路径」，
    临时库被静默删除 —— 恰恰是最需要留痕的场景丢失了现场
    （SKILL §6.1「失败后被跳过 / 中断 → 保留」）。

    teardown 阶段不记：那时夹具的清理逻辑已经执行完毕，补记无意义。
    """
    report = yield
    if report.when in ("setup", "call") and report.failed:
        FAILED_TESTS.add(item.nodeid)
    return report


def pytest_sessionfinish(session, exitstatus) -> None:  # type: ignore[no-untyped-def]
    """会话结束时打印被保留的临时库与清理方式。

    **幂等**：同一份清单可能被触达两次 —— 本模块作为 pytest 插件会被
    pytest 调用一次，``tests/integration/lifecycle/`` 的 conftest 也会显式
    调用一次（那边的失败用例同样会往本模块的清单里写）。重复输出同一份
    清单只是噪音，因此整场会话**只打印一次**。
    """
    global _保留现场已汇总
    if _保留现场已汇总:
        return
    if not RETAINED_DATABASES:
        return
    _保留现场已汇总 = True
    reporter = session.config.pluginmanager.getplugin("terminalreporter")
    message = [
        "以下临时库因存在失败用例被保留（未自动删除），可手动查看或清理：",
    ]
    for name in RETAINED_DATABASES:
        message.append(f"  - {name}")
        message.append(f"      psql -d {_redacted_url()} -c 'DROP DATABASE IF EXISTS \"{name}\"'")
    if reporter is not None:
        reporter.write_sep("=", "保留的测试现场")
        for line in message:
            reporter.write_line(line)


def _redacted_url() -> str:
    """返回**去掉口令**的管理库连接串 —— 清理命令会进终端 / CI 日志。"""
    parsed = urlparse(ADMIN_DATABASE_URL)
    if parsed.password is None:
        return ADMIN_DATABASE_URL
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    user = parsed.username or ""
    return f"postgresql://{user}:***@{host}{port}{parsed.path}"


# --------------------------------------------------------------------------------------
# 安全护栏
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="session", autouse=True)
def admin_target_guard() -> None:
    """确保管理库连接指向的是**测试实例**，不是开发库 / 生产库。

    默认只允许本机地址（127.0.0.1 / localhost / ::1），且目标必须是
    PostgreSQL 管理库（``postgres`` / ``template1``）。
    指向远端实例必须显式设置 ``EA_TEST_ALLOW_NONLOCAL_ADMIN=1`` ——
    误配环境变量时，本套件会建库、删库，并在受保护库上尝试执行破坏性脚本。

    判定逻辑见 :func:`tests.integration.database.safety.check_admin_target`。
    """
    if settings.REQUIRE_EXPLICIT_ADMIN_URL and not os.environ.get(
        "EA_TEST_ADMIN_DATABASE_URL"
    ):
        pytest.fail(
            "已启用 EA_TEST_REQUIRE_EXPLICIT_ADMIN_URL=1，但未设置 "
            "EA_TEST_ADMIN_DATABASE_URL。\n"
            "测试库地址必须显式指定，不允许依赖默认值。请设置后重跑。"
        )

    try:
        check_admin_target(
            ADMIN_DATABASE_URL,
            allow_nonlocal=settings.ALLOW_NONLOCAL_ADMIN,
        )
    except SafetyViolationError as exc:
        pytest.fail(str(exc))


@pytest.fixture(scope="session")
def destructive_allowed() -> bool:
    """本实例是否允许执行破坏性脚本（``dev_reset_db.sql``）。

    本机实例默认允许 —— 它是 compose 起的独立测试实例，数据在 tmpfs 上。
    远端实例必须额外显式设置 ``EA_TEST_ALLOW_DESTRUCTIVE=1``。

    **必须把判定结果返回给用例**（返回类型是 ``bool``，不是 ``None``）：
    用例靠这个值决定「执行破坏性脚本」还是「跳过」。
    此前本夹具声明返回 ``None`` 且未返回判定结果 —— 值恒为假，
    于是三个破坏性脚本用例在本机实例上也**永远被跳过**，
    「脚本守卫在受保护库上确实会拒绝」这条断言从未真正执行过。

    :raises SafetyViolationError: 远端实例且未授权。
    """
    target = check_admin_target(
        ADMIN_DATABASE_URL,
        allow_nonlocal=settings.ALLOW_NONLOCAL_ADMIN,
    )
    return check_destructive_allowed(
        target,
        allow_nonlocal_admin=settings.ALLOW_NONLOCAL_ADMIN,
        allow_destructive=settings.ALLOW_DESTRUCTIVE,
    )


# --------------------------------------------------------------------------------------
# 设计文档
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="session")
def design_spec() -> DesignSpec:
    """设计文档解析结果（会话级共享）。"""
    return load_design_spec()


# --------------------------------------------------------------------------------------
# psql
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="session")
def psql_binary() -> str:
    """psql 客户端可执行文件路径。

    找不到 psql 属于**环境问题**，直接失败而不是跳过 —— 跳过等于用「没跑」掩盖问题。
    """
    if not PSQL_BINARY:
        pytest.fail(
            "未找到 psql 客户端。init_db.sql 依赖 psql 元命令 \\ir，"
            "请安装 PostgreSQL 客户端，或用 EA_TEST_PSQL 指定可执行文件路径。"
        )
    return PSQL_BINARY


def run_psql(
    database_url: str,
    sql_file: Path,
    *,
    cwd: Path = REPO_ROOT,
    psql: str | None = None,
    single_transaction: bool = False,
) -> subprocess.CompletedProcess[str]:
    """用 psql 执行一个 SQL 脚本，返回执行结果。

    :param single_transaction: 用 ``psql -1`` 把整个脚本放进一个事务，
        出错时整体回滚 —— 用于在模板库这类**不能被污染**的目标上做验证。
    """
    binary = psql or PSQL_BINARY
    assert binary, "psql 不可用"
    command = [binary, "-X"]  # -X：不读 ~/.psqlrc，保证行为可复现
    if single_transaction:
        command.append("-1")
    command += [
        "-v",
        "ON_ERROR_STOP=1",
        "-d",
        database_url,
        "-f",
        str(sql_file),
    ]
    return subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)


# --------------------------------------------------------------------------------------
# 数据库生命周期
# --------------------------------------------------------------------------------------


def _url_for_database(database_url: str, database: str) -> str:
    """把管理库连接串的库名换成目标库名。

    ``conninfo_to_dict`` 的取值类型是 ``str | int | None``，
    而 ``make_conninfo`` 只接受字符串 —— 这里统一转成字符串。
    """
    info = {key: str(value) for key, value in conninfo_to_dict(database_url).items()}
    info["dbname"] = database
    return make_conninfo(**info)


def _create_database(admin_connection: psycopg.Connection, name: str) -> None:
    """建库，并把库名登记进本次会话的白名单。"""
    admin_connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    CREATED_DATABASES.add(name)


def _drop_database(admin_connection: psycopg.Connection, name: str) -> None:
    """删除临时库 —— 只允许删除本套件自己建的、带固定前缀的库。

    两道校验（见 :func:`safety.check_database_name`）：

    1. 名字带固定前缀 —— 挡掉一切非测试库；
    2. 名字在本次会话创建集合里 —— 挡掉「前缀碰巧对上但不是我建的」。

    删除是**幂等**的：库已不存在时不算失败。
    """
    check_database_name(name, prefix=DATABASE_PREFIX, known=CREATED_DATABASES)
    admin_connection.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE datname = %s AND pid <> pg_backend_pid()",
        (name,),
    )
    admin_connection.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
    CREATED_DATABASES.discard(name)


@pytest.fixture(scope="session")
def admin_connection() -> Iterator[psycopg.Connection]:
    """管理库连接（autocommit，用于建库/删库）。"""
    connection = psycopg.connect(ADMIN_DATABASE_URL, autocommit=True)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def create_database(
    admin_connection: psycopg.Connection, request: pytest.FixtureRequest
) -> Iterator[Callable[[], tuple[str, str]]]:
    """用例级临时库工厂：产出 (库名, 连接串)，用例结束自动销毁。

    用例失败时保留该库（连同数据），交由 ``pytest_sessionfinish`` 打印清理方式。
    保留现场是**有意为之**（SKILL §6.1 / §11.2）：现场是排查缺陷的唯一证据。
    """
    created: list[str] = []

    def factory() -> tuple[str, str]:
        name = f"{DATABASE_PREFIX}{uuid.uuid4().hex[:12]}"
        _create_database(admin_connection, name)
        created.append(name)
        return name, _url_for_database(ADMIN_DATABASE_URL, name)

    try:
        yield factory
    finally:
        for name in created:
            if request.node.nodeid in FAILED_TESTS:
                RETAINED_DATABASES.append(name)
                continue
            _drop_database(admin_connection, name)


@pytest.fixture(scope="session")
def test_database(
    admin_connection: psycopg.Connection,
    psql_binary: str,
) -> Iterator[dict[str, str]]:
    """会话级测试库：新建 → 用 init_db.sql 初始化 → 用完销毁。

    初始化走的是真实入口脚本（psql + \\ir），因此「初始化流程」在每个测试会话里
    都被真实验证一遍，而不是只测一次。
    """
    name = f"{DATABASE_PREFIX}{uuid.uuid4().hex[:12]}"
    _create_database(admin_connection, name)
    url = _url_for_database(ADMIN_DATABASE_URL, name)
    try:
        result = run_psql(url, INIT_SQL, psql=psql_binary)
        assert result.returncode == 0, (
            f"init_db.sql 初始化失败：\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
        yield {"name": name, "url": url}
    finally:
        if FAILED_TESTS:
            RETAINED_DATABASES.append(name)
        else:
            _drop_database(admin_connection, name)


@pytest.fixture
def initialized_database(
    create_database: Callable[[], tuple[str, str]],
    psql_binary: str,
) -> dict[str, str]:
    """用例级「已初始化」的临时库：建库 → 跑 init_db.sql → 用完销毁。

    与会话级 :func:`test_database` 的区别：**每个用例一份**。
    会写数据的用例必须用它 —— 否则写入会落进会话级共享库，
    影响其他用例（用例之间必须互不影响）。

    失败时该库被保留（由 :func:`create_database` 的清理逻辑负责）。
    """
    name, url = create_database()
    result = run_psql(url, INIT_SQL, psql=psql_binary)
    assert result.returncode == 0, (
        f"init_db.sql 初始化失败：\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    return {"name": name, "url": url}


@pytest.fixture(scope="session")
def database_url(test_database: dict[str, str]) -> str:
    """会话级测试库连接串。"""
    return test_database["url"]


@pytest.fixture(scope="session")
def database_name(test_database: dict[str, str]) -> str:
    """会话级测试库名。"""
    return test_database["name"]


@pytest.fixture
def conn(database_url: str, request: pytest.FixtureRequest) -> Iterator[psycopg.Connection]:
    """用例级连接：用例通过则回滚清理，失败则提交保留现场。"""
    connection = psycopg.connect(database_url)
    connection.autocommit = False
    try:
        yield connection
    finally:
        if request.node.nodeid in FAILED_TESTS:
            with contextlib.suppress(psycopg.Error):  # pragma: no cover - 连接已断开
                connection.commit()
        else:
            with contextlib.suppress(psycopg.Error):  # pragma: no cover - 连接已断开
                connection.rollback()
        connection.close()


@pytest.fixture
def row_factory(conn: psycopg.Connection) -> RowFactory:
    """行工厂（基于当前连接的 catalog 推导）。"""
    return RowFactory(conn)


@pytest.fixture(scope="session")
def business_schemas() -> tuple[str, ...]:
    return BUSINESS_SCHEMAS
