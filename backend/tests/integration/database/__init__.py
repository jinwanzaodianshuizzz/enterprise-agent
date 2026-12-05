"""数据库集成测试套件。

用**真实 PostgreSQL** 验证数据库结构与约束，把「设计文档 ↔ DDL ↔ 实际行为」
三者钉在一起，防止后续变更悄悄破坏既有设计。

详见同目录 ``README.md``。

**并发夹具导出**：``concurrent_fixtures`` 的夹具（多独立 session、可真提交）
在此重新导出，便于其他测试包引入 —— 引入到测试模块 / conftest 命名空间后
pytest 即视为可用夹具。

快路径夹具（``db_engine`` / ``db_session``）与并发夹具**语义相反**，
不要混用：前者提交只释放 savepoint，后者提交是真提交。

**其他测试包引入并发夹具的完整清单**：``concurrent_sessions`` 依赖
``concurrent_engine``，后者又依赖 ``initialized_database`` —— 而后者连同
``create_database`` / ``admin_connection`` / ``admin_target_guard`` /
``psql_binary`` 都定义在 ``tests/integration/database/conftest.py``，
**只有本包内的用例能直接拿到**。因此跨包使用的 conftest 必须把这些
**一并重新导出**（与 ``tests/integration/api/conftest.py`` 的既有做法一致）：

.. code-block:: python

    from ..database.conftest import (  # noqa: F401
        admin_connection,
        admin_target_guard,
        create_database,
        initialized_database,
        psql_binary,
    )
    from tests.integration.database import concurrent_engine  # noqa: F401
    from tests.integration.database import concurrent_sessions  # noqa: F401

漏掉 ``admin_target_guard`` 会让本包的安全护栏在跨包场景失效 ——
**不要**只导出并发夹具。
"""

from .concurrent_fixtures import concurrent_engine, concurrent_sessions

__all__ = ["concurrent_engine", "concurrent_sessions"]
