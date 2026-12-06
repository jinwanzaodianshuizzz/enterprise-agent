"""导入顺序回归测试（2026-12-06 新增）。

**为什么需要** —— ``application/api/__init__.py`` 此前**急切**导入
``app.py``，把整个应用装配图拖进来；任何 ``iam`` 模块先被导入都会撞上
「部分初始化的模块」错误：

.. code-block:: text

    ImportError: cannot import name 'IdentityProvider' from partially
    initialized module 'enterprise_agent.application.iam.identity'

**这类缺陷靠普通单测抓不到** —— 现有用例恰好都先导入
``application.api.app``，顺序「碰巧」是对的。

**本文件的做法** —— **每个导入顺序都在一个全新的解释器里试**
（``subprocess``），否则 pytest 进程里早就导入过了，测不出顺序问题。
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

pytestmark = pytest.mark.unit

#: 必须能**单独先导入**的模块 —— 它们是「被 API 层反向依赖」的那一批。
_先行导入清单 = (
    "enterprise_agent.application.iam.identity",
    "enterprise_agent.application.iam.token_identity",
    "enterprise_agent.application.iam.auth_service",
    "enterprise_agent.application.iam.password",
    "enterprise_agent.application.iam.tokens",
    "enterprise_agent.application.iam.repository",
    "enterprise_agent.application.iam.models",
)


def _在新解释器里导入(语句: str) -> subprocess.CompletedProcess[str]:
    """在一个**全新**解释器里执行导入语句。

    :param 语句: 要执行的 Python 语句。
    :return: 子进程结果。
    """
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(语句)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("模块名", _先行导入清单)
def test_先行导入不触发循环导入(模块名: str) -> None:
    """**先**导入 ``iam`` 模块不得失败 —— 导入顺序不该决定成败。"""
    结果 = _在新解释器里导入(f"import {模块名}")

    assert 结果.returncode == 0, (
        f"先导入 {模块名} 失败（导入顺序触发了循环导入）：\n{结果.stderr}"
    )


def test_先行导入后仍能拿到create_app() -> None:
    """先导入 ``iam`` 模块后，**仍能**从 api 包取到 ``create_app``。"""
    结果 = _在新解释器里导入(
        """
        import enterprise_agent.application.iam.identity
        from enterprise_agent.application.api import create_app
        assert callable(create_app)
        print("ok")
        """
    )

    assert 结果.returncode == 0, f"取用 create_app 失败：\n{结果.stderr}"
    assert "ok" in 结果.stdout


def test_先行导入子模块不拖入整个应用装配图() -> None:
    """导入 ``application.api.exceptions`` **不应**把 ``app.py`` 拉进来。

    **为什么要这条** —— 惰性导出的**目的**就是「子模块的导入不拖整图」。
    若哪天有人把 ``app.py`` 改回急切导入，这条会红。
    """
    结果 = _在新解释器里导入(
        """
        import enterprise_agent.application.api.exceptions
        import sys
        assert "enterprise_agent.application.api.app" not in sys.modules, (
            "导入 api 子模块把 app.py 拖进来了 —— 惰性导出失效"
        )
        print("ok")
        """
    )

    assert 结果.returncode == 0, f"子模块导入拖入了整个应用图：\n{结果.stderr}"
