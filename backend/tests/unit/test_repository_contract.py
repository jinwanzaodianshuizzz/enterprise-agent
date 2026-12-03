"""Repository 契约的 **AST 级静态守卫**
（Phase 0.5C-01 · EA-05C01-T05 ~ T07 · Issue #21 / #22 / #23）。

把 Spec D6 的四条硬约定从「靠人读代码」变成「CI 可判定」：

1. **不调用** ``commit()`` / ``rollback()`` —— 事务边界由调用方划定；
2. **不捕获并吞掉异常** —— 异常向上传播；
3. **不返回裸 ORM 对象** —— 返回领域值对象；
4. **不直接持有连接** —— 只用传入的会话。

**为什么用 AST 而不是行为测试**：行为测试能证明「某条路径下写入不可见」，
但**证明不了**「源码里没有第二处 ``commit()``」——
新写一个方法顺手调了 ``session.commit()``，既有行为测试可能仍然全绿
（若那条路径没被覆盖）。静态守卫覆盖**全部方法**，包括尚未被测到的。

**为什么这条守卫独立成文件**：它管的是**仓储契约**，
与 :mod:`tests.unit.test_architecture_imports` 管的**分层 / 驱动直连**
是两类不同的红线。

本模块只做判定，不修改源码。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

#: 源码根目录。
源码根 = Path(__file__).resolve().parents[2] / "src" / "enterprise_agent"

#: 被判定为「仓储」的模块 —— 文件名以 ``repository.py`` 结尾。
仓储文件名 = "repository.py"


@dataclass(frozen=True)
class 违规记录:
    """一条仓储契约违规。"""

    规则: str
    位置: str
    说明: str


def _仓储文件() -> list[Path]:
    """列出全部仓储模块。"""
    return sorted(源码根.rglob(仓储文件名))


def _调用名(节点: ast.Call) -> str | None:
    """取出调用目标的名字（``x.commit()`` → ``commit``）。"""
    函数 = 节点.func
    if isinstance(函数, ast.Attribute):
        return 函数.attr
    if isinstance(函数, ast.Name):
        return 函数.id
    return None


def 规则一_不得自行提交或回滚(源码: str, 位置: str) -> list[违规记录]:
    """仓储代码中不得出现 ``commit()`` / ``rollback()`` 调用。

    **只看属性调用**（``session.commit()``）与裸名调用（``commit()``）——
    ``await session.commit()`` 是属性调用，``self._session.commit()`` 也是。
    """
    违规: list[违规记录] = []
    for 节点 in ast.walk(ast.parse(源码)):
        if not isinstance(节点, ast.Call):
            continue
        名字 = _调用名(节点)
        if 名字 in {"commit", "rollback"}:
            违规.append(
                违规记录(
                    规则="仓储自行提交 / 回滚",
                    位置=f"{位置}:{节点.lineno}",
                    说明=(
                        f"不得调用 {名字}() —— 事务边界由调用方用 "
                        "transaction() / read_session() 划定"
                    ),
                )
            )
    return 违规


def 规则二_不得吞掉异常(源码: str, 位置: str) -> list[违规记录]:
    """仓储代码中不得出现 ``except`` —— 异常必须向上传播。

    **为什么连 ``except`` 本身都禁**：即使异常被重新抛出，包装成新异常
    也会**掩盖故障类型**（数据库连接失败与「记录不存在」被混为一谈）。
    Spec D6 要求「不捕获并吞掉异常」；本守卫采取更严格的口径：
    仓储层**完全不写** ``except``，让 SQLAlchemy / psycopg 的原始异常
    直接冒泡到调用方。
    """
    违规: list[违规记录] = []
    for 节点 in ast.walk(ast.parse(源码)):
        if isinstance(节点, ast.ExceptHandler):
            违规.append(
                违规记录(
                    规则="仓储捕获异常",
                    位置=f"{位置}:{节点.lineno}",
                    说明="仓储不得捕获异常 —— 异常向上传播，由 transaction() 触发回滚",
                )
            )
    return 违规


def 规则三_返回值不得标注为ORM模型(源码: str, 位置: str) -> list[违规记录]:
    """仓储方法的**返回类型注解**不得是 ORM 模型类。

    判定口径：``async def f(...) -> AgentTask:`` 即违规 ——
    声明返回 ORM 对象，等于把「上层拿到的就是 ORM 实例」写进了签名。
    返回领域值对象（``TaskRecord`` 等）或 ``None`` 是合规的。

    **为什么用返回注解而不是 ``return`` 表达式**：``return obj``
    里的 ``obj`` 是局部变量名，靠名字判断不可靠；而**返回注解是契约** ——
    它是调用方唯一能依赖的静态信息。注解写错就是契约写错。

    **ORM 模型名从哪来**：取自**真实的** ``MetaData`` ——
    即「哪些类是 ORM 模型」是**事实**，不是靠名字猜的。
    """
    违规: list[违规记录] = []
    for 节点 in ast.walk(ast.parse(源码)):
        if not isinstance(节点, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        返回注解 = 节点.returns
        if 返回注解 is None:
            continue
        注解名 = _注解根名(返回注解)
        if 注解名 in _ORM模型名():
            违规.append(
                违规记录(
                    规则="仓储返回 ORM 对象",
                    位置=f"{位置}:{节点.lineno}",
                    说明=f"返回注解不得是 ORM 模型 {注解名} —— 应返回领域值对象",
                )
            )
    return 违规


def _注解根名(注解: ast.expr) -> str:
    """取出返回注解的根名字（``list[TaskRecord]`` → ``list``）。"""
    if isinstance(注解, ast.Name):
        return 注解.id
    if isinstance(注解, ast.Attribute):
        return 注解.attr
    if isinstance(注解, ast.Subscript):
        return _注解根名(注解.value)
    if isinstance(注解, ast.BinOp):  # ``X | None``
        return _注解根名(注解.left)
    return ""


_ORM模型名缓存: set[str] | None = None


def _ORM模型名() -> set[str]:
    """全部 ORM 模型类名 —— 取自**真实的** ``MetaData``。

    「哪些类是 ORM 模型」是**事实**，不该靠名字猜。
    导入装配入口以登记全部业务表（见 ADR-0023「实施口径」第 2 条）。
    """
    global _ORM模型名缓存
    if _ORM模型名缓存 is None:
        import enterprise_agent.application.orm_registry  # noqa: F401
        from enterprise_agent.infrastructure.database.orm import Base

        _ORM模型名缓存 = {映射.class_.__name__ for 映射 in Base.registry.mappers}
    return _ORM模型名缓存


def 规则四_不得持有连接(源码: str, 位置: str) -> list[违规记录]:
    """仓储**不得在 `__init__` 或属性上持有会话 / 引擎 / 连接。

    判定口径：类体里不得出现名为 ``session`` / ``engine`` / ``connection``
    / ``session_factory`` 的**属性声明**（``self.xxx = ...``）。
    """
    违规: list[违规记录] = []
    for 节点 in ast.walk(ast.parse(源码)):
        if not isinstance(节点, ast.ClassDef):
            continue
        for 子 in ast.walk(节点):
            if not isinstance(子, ast.Attribute):
                continue
            if not isinstance(子.ctx, ast.Store):
                continue
            if 子.attr in {"session", "engine", "connection", "session_factory"}:
                违规.append(
                    违规记录(
                        规则="仓储持有连接",
                        位置=f"{位置}:{子.lineno}",
                        说明=f"仓储不得持有 {子.attr} —— 会话只作为方法参数在调用链上流动",
                    )
                )
    return 违规


def 扫描仓储() -> list[违规记录]:
    """扫描全部仓储模块，返回全部违规。"""
    违规: list[违规记录] = []
    for 路径 in _仓储文件():
        源码 = 路径.read_text(encoding="utf-8")
        位置 = str(路径)
        违规.extend(规则一_不得自行提交或回滚(源码, 位置))
        违规.extend(规则二_不得吞掉异常(源码, 位置))
        违规.extend(规则三_返回值不得标注为ORM模型(源码, 位置))
        违规.extend(规则四_不得持有连接(源码, 位置))
    return 违规


# --------------------------------------------------------------------------------------
# 规则一：不自行提交 / 回滚
# --------------------------------------------------------------------------------------


def test_规则一_仓储调用commit被检出() -> None:
    """反例：仓储里出现 ``session.commit()`` → 检出。"""
    违规 = 规则一_不得自行提交或回滚(
        "async def f(self, session):\n    await session.commit()\n", "x.py"
    )

    assert 违规, "commit() 未被检出"
    assert "commit" in 违规[0].说明


def test_规则一_仓储调用rollback被检出() -> None:
    """反例：仓储里出现 ``session.rollback()`` → 检出。"""
    违规 = 规则一_不得自行提交或回滚(
        "async def f(self, session):\n    await session.rollback()\n", "x.py"
    )

    assert 违规, "rollback() 未被检出"


def test_规则一_仓储出现flush不违规() -> None:
    """正例：``flush()`` **允许** —— 它不是提交，只把 INSERT 送到数据库。"""
    违规 = 规则一_不得自行提交或回滚(
        "async def f(self, session):\n    await session.flush()\n", "x.py"
    )

    assert 违规 == []


def test_规则一_文档字符串提到commit不误伤() -> None:
    """正例：docstring 里解释「为什么不 commit」**不**算调用。"""
    源码 = '"""本仓储不调用 commit() —— 事务边界由调用方划定。"""\n'

    assert 规则一_不得自行提交或回滚(源码, "x.py") == []


# --------------------------------------------------------------------------------------
# 规则二：不吞异常
# --------------------------------------------------------------------------------------


def test_规则二_仓储捕获异常被检出() -> None:
    """反例：仓储里出现 ``except`` → 检出。"""
    违规 = 规则二_不得吞掉异常(
        "async def f(self, session):\n"
        "    try:\n"
        "        await session.execute(q)\n"
        "    except Exception:\n"
        "        pass\n",
        "x.py",
    )

    assert 违规, "except 未被检出"


def test_规则二_仓储没有except不违规() -> None:
    """正例：正常仓储代码没有 ``except``。"""
    违规 = 规则二_不得吞掉异常(
        "async def f(self, session):\n    result = await session.execute(q)\n", "x.py"
    )

    assert 违规 == []


# --------------------------------------------------------------------------------------
# 规则三：不返回 ORM 对象
# --------------------------------------------------------------------------------------


def test_规则三_返回注解为ORM模型被检出() -> None:
    """反例：方法返回注解是 ORM 模型 → 检出。"""
    源码 = (
        "from enterprise_agent.runtime.task.models import AgentTask\n"
        "\n"
        "class Repo:\n"
        "    async def find(self, session, key) -> AgentTask:\n"
        "        return await session.get(AgentTask, key)\n"
    )

    违规 = 规则三_返回值不得标注为ORM模型(源码, "x.py")

    assert 违规, "返回 ORM 对象的注解未被检出"
    assert "AgentTask" in 违规[0].说明


def test_规则三_返回值为领域对象不违规() -> None:
    """正例：返回注解是领域值对象 → 合规。"""
    源码 = (
        "from enterprise_agent.runtime.task.models import AgentTask\n"
        "\n"
        "class Repo:\n"
        "    async def find(self, session, key) -> TaskRecord | None:\n"
        "        return None\n"
    )

    assert 规则三_返回值不得标注为ORM模型(源码, "x.py") == []


# --------------------------------------------------------------------------------------
# 规则四：不持有连接
# --------------------------------------------------------------------------------------


def test_规则四_仓储持有session被检出() -> None:
    """反例：仓储在属性上持有会话 → 检出。"""
    违规 = 规则四_不得持有连接(
        "class Repo:\n"
        "    def __init__(self, session):\n"
        "        self.session = session\n",
        "x.py",
    )

    assert 违规, "持有 session 未被检出"
    assert "session" in 违规[0].说明


def test_规则四_仓储正常实现不违规() -> None:
    """正例：会话只作为方法参数传递 → 合规。"""
    违规 = 规则四_不得持有连接(
        "class Repo:\n"
        "    def __init__(self, to_dto):\n"
        "        self._to_dto = to_dto\n"
        "\n"
        "    async def find(self, session, key):\n"
        "        return await session.get(self.model, key)\n",
        "x.py",
    )

    assert 违规 == []


# --------------------------------------------------------------------------------------
# 真实源码树回归哨兵
# --------------------------------------------------------------------------------------


def test_真实仓储源码无契约违规() -> None:
    """对**真实仓储源码**跑一遍全量判定 —— 回归哨兵。"""
    违规 = 扫描仓储()

    assert 违规 == [], "仓储契约违规:\n" + "\n".join(
        f"[{项.规则}] {项.位置} —— {项.说明}" for 项 in 违规
    )


def test_仓储文件确实存在() -> None:
    """守卫本身的有效性前提：确实扫到了仓储文件。

    没有这一条，「真实仓储源码无契约违规」可能只是**扫到了 0 个文件**的空断言。
    """
    文件 = _仓储文件()

    assert len(文件) >= 8, f"扫到的仓储文件过少（{len(文件)} 个）—— 守卫可能失效"
