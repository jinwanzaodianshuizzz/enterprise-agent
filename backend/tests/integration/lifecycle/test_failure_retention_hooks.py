"""失败留痕钩子的回归守卫。

（Phase 0.6-01 验收修复 · H2）

**背景**：``tests/integration/lifecycle/`` 的 conftest 一度**只生效了 Redis 一侧**
的失败记录 —— 两侧的 ``pytest_runtest_makereport`` **同名**，
直接 ``import`` 两份时**后一个覆盖前一个**，于是数据库侧的失败集合从未被写入，
PG 临时库在用例失败时被**静默删除** —— 恰恰是最需要留痕的场景丢了现场。

**这条守卫防的是什么**：防止有人再次用「直接 import 两份 conftest」的写法
把数据库侧的失败记录弄丢。钩子本身**不直接测试**（那是 pytest 的行为），
本用例直接**驱动钩子**并断言**两个失败集合都收到了记录**。

**为什么用「模拟失败报告」而不是「真的让用例失败」**：真的失败会污染整场会话
（失败现场被保留、用例计入失败统计），不可接受。

**为什么层标记是 ``integration``（而不是 ``unit``）**：本守卫要 import
两侧的 conftest 模块（失败集合与保留清单就定义在那里），
而 ``tests/integration/database/conftest.py`` **顶层** ``import psycopg``
（``psycopg`` 属 **integration 依赖组**）。放进 ``tests/unit/`` 会让
CI ② 无依赖阶段（只装 test 组）**收集期直接 ImportError**。
本用例**不需要** PG / Redis 实例，但**需要** integration 组的依赖 ——
按「依赖可用性」定层，故标 ``integration``。
"""

from __future__ import annotations

import shutil
import tempfile
from types import SimpleNamespace
from typing import Any

import pytest

from ..database import conftest as db_conftest
from ..redis import conftest as redis_conftest
from . import conftest as lifecycle_conftest

pytestmark = pytest.mark.integration


class _假用例:
    """只提供 ``nodeid`` 的假用例对象 —— 钩子只用这一项。"""

    def __init__(self, nodeid: str) -> None:
        self.nodeid = nodeid


@pytest.fixture(autouse=True)
def _隔离全局失败集合() -> Any:
    """**用例结束后恢复两侧的全局失败集合**。

    本模块的用例会往 ``FAILED_TESTS`` 里写**伪造的** nodeid ——
    若不恢复，这些伪造记录会**泄漏到同一会话的其它用例**：
    ``tests/integration/database/conftest.py`` 的会话级 ``test_database``
    以「``FAILED_TESTS`` 非空」判定「有失败」并保留临时库，
    于是**全绿的会话也会被判为有失败**、留下误导性的保留现场提示。

    因此这里**快照 → 用例 → 还原**，两侧的失败集合在本模块内
    仍是**真实的那两个对象**（钩子写的正是它们），只是不外泄。
    """
    原始数据库 = set(db_conftest.FAILED_TESTS)
    原始Redis = set(redis_conftest.FAILED_TESTS)
    try:
        yield
    finally:
        db_conftest.FAILED_TESTS.clear()
        db_conftest.FAILED_TESTS.update(原始数据库)
        redis_conftest.FAILED_TESTS.clear()
        redis_conftest.FAILED_TESTS.update(原始Redis)


def _驱动钩子(nodeid: str, *, 阶段: str, 失败: bool) -> None:
    """驱动 ``pytest_runtest_makereport`` 包装钩子并喂给它一份报告。

    包装式钩子（``wrapper=True``）的协议是：先 ``yield`` 出去，
    pytest 拿到报告后把报告 ``send`` 回来，钩子在 ``yield`` 之后的部分
    才会执行 —— 这正是「记录失败」那段逻辑所在的位置。
    """
    生成器 = lifecycle_conftest.pytest_runtest_makereport(
        _假用例(nodeid), SimpleNamespace()
    )
    next(生成器)
    报告 = SimpleNamespace(when=阶段, failed=失败)
    with pytest.raises(StopIteration):
        生成器.send(报告)


def test_失败用例同时记入数据库与Redis两侧() -> None:
    """失败用例 → **两个**失败集合都收到记录。"""
    nodeid = "tests/integration/lifecycle/test_failure_retention_hooks.py::假失败"
    db_conftest.FAILED_TESTS.discard(nodeid)
    redis_conftest.FAILED_TESTS.discard(nodeid)

    _驱动钩子(nodeid, 阶段="call", 失败=True)

    assert nodeid in db_conftest.FAILED_TESTS, "数据库侧失败记录丢失 —— 临时库会被静默删除"
    assert nodeid in redis_conftest.FAILED_TESTS, "Redis 侧失败记录丢失"


def test_setup阶段失败同样被记录() -> None:
    """**setup 阶段**失败也要记 —— 夹具自身抛错同样算失败，必须留痕。"""
    nodeid = "tests/integration/lifecycle/test_failure_retention_hooks.py::假setup失败"
    db_conftest.FAILED_TESTS.discard(nodeid)
    redis_conftest.FAILED_TESTS.discard(nodeid)

    _驱动钩子(nodeid, 阶段="setup", 失败=True)

    assert nodeid in db_conftest.FAILED_TESTS
    assert nodeid in redis_conftest.FAILED_TESTS


def test_通过的用例不被记录() -> None:
    """通过的用例**不**进失败集合 —— 否则现场会被无谓地保留。"""
    nodeid = "tests/integration/lifecycle/test_failure_retention_hooks.py::假通过"
    db_conftest.FAILED_TESTS.discard(nodeid)
    redis_conftest.FAILED_TESTS.discard(nodeid)

    _驱动钩子(nodeid, 阶段="call", 失败=False)

    assert nodeid not in db_conftest.FAILED_TESTS
    assert nodeid not in redis_conftest.FAILED_TESTS


def test_teardown阶段不记录() -> None:
    """teardown 阶段不记 —— 那时清理逻辑已执行完毕，补记无意义。"""
    nodeid = "tests/integration/lifecycle/test_failure_retention_hooks.py::假teardown失败"
    db_conftest.FAILED_TESTS.discard(nodeid)
    redis_conftest.FAILED_TESTS.discard(nodeid)

    _驱动钩子(nodeid, 阶段="teardown", 失败=True)

    assert nodeid not in db_conftest.FAILED_TESTS
    assert nodeid not in redis_conftest.FAILED_TESTS


class _假终端报告器:
    """记录写入次数的假终端报告器。"""

    def __init__(self) -> None:
        self.写入次数 = 0

    def write_sep(self, *args: Any, **kwargs: Any) -> None:
        self.写入次数 += 1

    def write_line(self, *args: Any, **kwargs: Any) -> None:
        self.写入次数 += 1


class _假插件管理器:
    """返回假终端报告器的假插件管理器。"""

    def __init__(self, 报告器: _假终端报告器) -> None:
        self._报告器 = 报告器

    def getplugin(self, name: str) -> _假终端报告器:
        return self._报告器


def test_保留现场清单只汇总一次() -> None:
    """两侧的 ``pytest_sessionfinish`` 必须**幂等** —— 整场会话只打印一次。

    同一份清单会被触达两次：本模块作为 pytest 插件被调用一次，
    ``tests/integration/lifecycle/`` 的 conftest 也会显式调用一次。

    **断言的是「输出次数」而不是「标志位」** —— 标志位可以被直接重置，
    那样测的就不是幂等了。真正要守的是：**第二次调用不得再写一遍清单**。
    """
    原始标记 = {
        "db": db_conftest._保留现场已汇总,
        "redis": redis_conftest._保留现场已汇总,
    }
    原始清单 = {
        "db": list(db_conftest.RETAINED_DATABASES),
        "redis": list(redis_conftest.RETAINED_PREFIXES),
    }
    try:
        db_conftest._保留现场已汇总 = False
        redis_conftest._保留现场已汇总 = False
        db_conftest.RETAINED_DATABASES.append("ea_test_假库名")
        redis_conftest.RETAINED_PREFIXES.append("ea_test:假前缀:")

        报告器 = _假终端报告器()
        假会话 = SimpleNamespace(config=SimpleNamespace(pluginmanager=_假插件管理器(报告器)))

        lifecycle_conftest.pytest_sessionfinish(假会话, 1)  # type: ignore[arg-type]
        首次写入 = 报告器.写入次数
        assert 首次写入 > 0, "首次调用必须输出保留现场清单"

        # **第二次调用不得再写一遍** —— 这才是幂等的实际含义。
        lifecycle_conftest.pytest_sessionfinish(假会话, 1)  # type: ignore[arg-type]
        assert 报告器.写入次数 == 首次写入, "重复调用又输出了一遍保留现场清单"
    finally:
        db_conftest._保留现场已汇总 = 原始标记["db"]
        redis_conftest._保留现场已汇总 = 原始标记["redis"]
        db_conftest.RETAINED_DATABASES[:] = 原始清单["db"]
        redis_conftest.RETAINED_PREFIXES[:] = 原始清单["redis"]


def test_两侧失败集合是彼此独立的集合对象() -> None:
    """两侧的失败集合**不是同一个对象** —— 否则一边清空会连带清掉另一边。

    这条断言看似多余，但正是「直接 import 两份 conftest」这种写法下
    最容易踩的坑：两个模块各有一份同名集合，谁也不是谁的别名。
    """
    assert db_conftest.FAILED_TESTS is not redis_conftest.FAILED_TESTS


def test_生命周期conftest没有直接import两份同名钩子() -> None:
    """**静态**守卫：生命周期 conftest 里不得出现两个同名钩子的直接 import。

    直接 import 会让后一个**覆盖**前一个 —— 只有 Redis 一侧生效。
    正确做法是**在本地定义一个包装钩子**，显式写进两个失败集合。
    """
    import ast
    from pathlib import Path

    源文件 = Path(__file__).with_name("conftest.py")
    树 = ast.parse(源文件.read_text(encoding="utf-8"))
    导入的钩子名: list[str] = []
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.ImportFrom):
            for 别名 in 节点.names:
                if 别名.name.startswith("pytest_"):
                    导入的钩子名.append(别名.name)
    assert not 导入的钩子名, (
        "生命周期 conftest 不得直接 import 他人的 pytest_* 钩子 —— "
        f"同名钩子会互相覆盖：{导入的钩子名}"
    )


def test_两侧conftest都暴露了失败集合与保留清单() -> None:
    """两侧 conftest 都必须暴露 ``FAILED_TESTS`` 与保留清单 —— 钩子要写它们。"""
    assert isinstance(db_conftest.FAILED_TESTS, set)
    assert isinstance(db_conftest.RETAINED_DATABASES, list)
    assert isinstance(redis_conftest.FAILED_TESTS, set)
    assert isinstance(redis_conftest.RETAINED_PREFIXES, list)


def test_钩子被pytest真正注册并派发() -> None:
    """在**子进程**里跑一次真实的 pytest，验证钩子确实被注册、确实被派发。

    **为什么必须起子进程**：

    * pytest 的插件注册发生在**收集期** —— 父进程已经收集完毕，
      再也验证不了「有没有被注册」；
    * 两侧的失败集合是**模块级全局** —— 在父进程里写真实的失败记录
      会污染本会话的现场判定。

    **这个守卫防的正是 H2 本身的形态**：钩子因为「同名覆盖」或
    「模块没被注册为插件」而**从未被 pytest 调用** ——
    手工驱动函数体（其余用例的做法）测不出这种回归。
    """
    import subprocess
    import sys
    from pathlib import Path

    后端根 = Path(__file__).resolve().parents[3]
    临时工程 = Path(tempfile.mkdtemp(prefix="ea_钩子派发_"))
    try:
        (临时工程 / "conftest.py").write_text(
            "import sys\n"
            "from tests.integration.database import conftest as db_conftest\n"
            "\n"
            "# **显式把生命周期 conftest 注册为插件** —— 这正是要验证的那一步。\n"
            "# （``pytest_plugins`` 只接受**模块名**字符串，不接受模块对象。）\n"
            "pytest_plugins = ['tests.integration.lifecycle.conftest']\n"
            "\n"
            "\n"
            "def pytest_sessionfinish(session, exitstatus):\n"
            "    失败集合 = db_conftest.FAILED_TESTS\n"
            "    sys.stdout.write('DB侧失败集合=' + ','.join(sorted(失败集合)) + '\\n')\n",
            encoding="utf-8",
        )
        (临时工程 / "test_故意失败.py").write_text(
            "def test_故意失败():\n"
            "    assert False, '故意失败：用于验证失败留痕钩子被派发'\n",
            encoding="utf-8",
        )

        结果 = subprocess.run(
            [sys.executable, "-m", "pytest", str(临时工程), "-p", "no:cacheprovider", "-q"],
            cwd=str(后端根),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        shutil.rmtree(临时工程, ignore_errors=True)

    输出 = 结果.stdout + 结果.stderr
    assert "DB侧失败集合=" in 输出, (
        f"子进程没有跑到会话结束钩子，钩子可能未注册。输出：\n{输出}"
    )
    # pytest 可能给这行加上前缀（终端输出会带调用点），故按标记**截取**，
    # 而不是要求整行以标记开头。
    起点 = 输出.find("DB侧失败集合=")
    assert 起点 >= 0, f"子进程没有输出失败集合标记。输出：\n{输出}"
    标记行 = 输出[起点 + len("DB侧失败集合=") :].splitlines()[0]
    assert "test_故意失败" in 标记行, (
        f"钩子未被 pytest 派发 —— 数据库侧失败集合为空。输出：\n{输出}"
    )
