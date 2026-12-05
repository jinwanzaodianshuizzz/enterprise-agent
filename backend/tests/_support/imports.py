"""测试用的 **import 扫描**共用原语。

**为什么要有它** —— 架构类断言（「某模块不得 import 某包」）需要读源码的
**语法树**，不能靠文本 grep：文本扫描会误判 —— 注释里的 import、docstring
里的示例代码、字符串字面量里的模块名、`__all__` 列表里的名字，
都会被当成真 import。

本模块把「怎么从 AST 里取出全部 import」这一件事收在一处，
供 ``tests/unit/test_architecture_imports.py`` 之外的架构类用例复用。

**与既有守卫的关系** —— ``tests/unit/test_architecture_imports.py`` 是
**架构守卫的权威副本**，它自带一份更完备的收集器（含 ``TYPE_CHECKING``
标记与相对导入层级判定），**不依赖**本模块。本模块服务的是
「针对单个模块的局部边界断言」这类用例（例如 ``runtime/ports/`` 不得
import Harness），它们需要的判定维度与守卫不同，共享的只是
「AST 解析」这一步。

**``TYPE_CHECKING`` 块同样计入** —— 架构边界不因类型检查期而豁免
（类型期耦合同样会造成分层渗透）。本模块的扫描覆盖 ``if TYPE_CHECKING:``
块内的 import。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import NamedTuple

__all__ = ["导入记录", "收集导入", "收集导入模块名"]


class 导入记录(NamedTuple):
    """一条 import 记录。

    :param 模块名: 被导入的模块名（绝对导入时是完整路径，相对导入时是相对部分）。
    :param 相对层级: 相对导入层级 —— ``0`` 表示绝对导入，``1`` 表示 ``from . import x``。
    :param 类型检查期: 该 import 是否位于 ``TYPE_CHECKING`` 块内。
    """

    模块名: str
    相对层级: int
    类型检查期: bool


def _是类型检查判断(节点: ast.expr) -> bool:
    """判断表达式是否为 ``TYPE_CHECKING`` 这个名字。"""
    if isinstance(节点, ast.Name):
        return 节点.id == "TYPE_CHECKING"
    if isinstance(节点, ast.Attribute):
        return 节点.attr == "TYPE_CHECKING"
    return False


def _遍历(节点: ast.AST, 类型检查期: bool, 结果: list[导入记录]) -> None:
    """递归遍历子树，收集 import。

    ``ast.walk`` 只遍历**后代**、不返回祖先，无法判断某节点是否在
    ``if TYPE_CHECKING:`` 块内 —— 这里手写递归，逐层传递「当前是否
    处于类型检查期」。
    """
    if isinstance(节点, ast.Import):
        for 别名 in 节点.names:
            结果.append(导入记录(别名.name, 0, 类型检查期))
    elif isinstance(节点, ast.ImportFrom):
        结果.append(导入记录(节点.module or "", 节点.level, 类型检查期))

    for 子节点 in ast.iter_child_nodes(节点):
        if isinstance(节点, ast.If) and _是类型检查判断(节点.test):
            _遍历(子节点, True, 结果)
        else:
            _遍历(子节点, 类型检查期, 结果)


def 收集导入(源码: str) -> list[导入记录]:
    """收集源码里的全部 import（含 ``TYPE_CHECKING`` 块内的）。

    :param 源码: 待解析的 Python 源码文本。
    """
    结果: list[导入记录] = []
    _遍历(ast.parse(源码), False, 结果)
    return 结果


def 收集导入模块名(路径: Path) -> list[str]:
    """读取文件并返回其全部 import 的模块名列表。

    相对导入（``from . import x``）的模块名为空串 —— 调用方若关心
    「是否跳出当前包」，应改用 :func:`收集导入` 拿相对层级。

    :param 路径: 待扫描的 ``.py`` 文件路径。
    """
    源码 = 路径.read_text(encoding="utf-8")
    return [记录.模块名 for 记录 in 收集导入(源码)]
