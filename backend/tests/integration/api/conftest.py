"""API 集成测试的夹具。

**只补 API 层特有的东西**：真实数据库夹具（临时库、psql、隔离护栏）
一律**复用** ``tests/integration/database/conftest.py`` —— 数据库专属逻辑
**不重复实现**（``tests/conftest.py`` 的纪律：各层不重复数据库管理逻辑）。

会话获取路径的用例需要一个**真实可用的会话工厂**，因此这里把数据库套件的
临时库夹具重新导出到 API 层 —— 用例直接用 ``initialized_database`` 即可拿到
一份「已初始化、可连」的独立库。
"""

from __future__ import annotations

from ..database.conftest import (  # noqa: F401 —— 夹具在此重新导出
    admin_connection,
    admin_target_guard,
    create_database,
    initialized_database,
    psql_binary,
)
from ..database.orm_fixtures import (  # noqa: F401 —— 夹具在此重新导出
    standalone_session_factory,
)
