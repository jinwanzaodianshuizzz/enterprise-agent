"""数据库测试相关的仓库路径常量。

集中定义，避免各测试模块各自推算路径。
"""

from __future__ import annotations

from pathlib import Path

# backend/tests/integration/database/paths.py
#   parents[0] = database
#   parents[1] = integration
#   parents[2] = tests
#   parents[3] = backend
#   parents[4] = 仓库根目录
REPO_ROOT = Path(__file__).resolve().parents[4]

DESIGN_DOC = REPO_ROOT / "docs" / "database" / "database-design.md"
INIT_SQL = REPO_ROOT / "scripts" / "init_db.sql"
VERSIONED_SQL_DIR = REPO_ROOT / "scripts" / "sql"
DEV_RESET_SQL = REPO_ROOT / "scripts" / "dev_reset_db.sql"

#: 设计文档定义但**有意不落 Phase 0.2B DDL** 的表（ADR-0017 六，延后至 Phase 4）。
DEFERRED_TABLES = frozenset({"app.skill_definition"})

#: 业务 Schema 清单（基线 §13.2 ~ §13.6）。
BUSINESS_SCHEMAS = ("iam", "app", "runtime", "approval", "knowledge")
