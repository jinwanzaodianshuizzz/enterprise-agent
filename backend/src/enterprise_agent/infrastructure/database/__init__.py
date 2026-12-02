"""数据库访问基础层（Infrastructure Layer）。

见 :mod:`enterprise_agent.infrastructure.database.engine`（引擎与会话工厂）、
:mod:`enterprise_agent.infrastructure.database.session`（事务边界）、
:mod:`enterprise_agent.infrastructure.database.resource`（连接池生命周期）。
"""

from enterprise_agent.infrastructure.database.engine import (
    DatabaseConfigurationError,
    create_engine,
    create_session_factory,
    normalize_dsn,
)
from enterprise_agent.infrastructure.database.resource import DatabaseResource
from enterprise_agent.infrastructure.database.session import read_session, transaction

__all__ = [
    "DatabaseConfigurationError",
    "DatabaseResource",
    "create_engine",
    "create_session_factory",
    "normalize_dsn",
    "read_session",
    "transaction",
]
