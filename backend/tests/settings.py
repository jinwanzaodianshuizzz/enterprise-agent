"""测试全局配置入口。

集中读取环境变量，避免各 conftest 各自读环境、各自兜底默认值 ——
**默认值不一致是测试环境问题最常见的来源**（一处连 15432、一处连 5432，
最后排查半天才发现连的不是同一个实例）。

所有配置项在此定义一次，其余模块一律从这里导入，**不再自行 os.environ.get**。
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

#: 仓库根目录（backend/ 的上一级）。
REPO_ROOT = Path(__file__).resolve().parents[2]

#: 测试用 PostgreSQL 的「管理库」连接串（用于 CREATE/DROP DATABASE）。
#: 默认指向 deploy/compose/compose.test.yaml 起的独立实例（端口 15432）；
#: 需要换实例时用环境变量覆盖。
ADMIN_DATABASE_URL = os.environ.get(
    "EA_TEST_ADMIN_DATABASE_URL",
    "postgresql://ea_test:testpass@127.0.0.1:15432/postgres",
)

#: psql 客户端路径（init_db.sql 里的 \ir 是 psql 元命令，必须用 psql 跑）。
PSQL_BINARY = os.environ.get("EA_TEST_PSQL") or shutil.which("psql")

#: 允许把测试指向**非本机**管理库时必须显式设置（见 tests/conftest.py 的守卫）。
#: 默认禁止：测试误连到远端实例 → 建库/删库会作用在别人的服务器上。
ALLOW_NONLOCAL_ADMIN = os.environ.get("EA_TEST_ALLOW_NONLOCAL_ADMIN") == "1"

#: 允许在**非本机**实例的受保护库（postgres / template1）上执行破坏性脚本时
#: 必须显式设置。本机测试实例无需设置（默认配置即可运行）。
ALLOW_DESTRUCTIVE = os.environ.get("EA_TEST_ALLOW_DESTRUCTIVE") == "1"

#: 本机地址白名单 —— 测试只允许连本机的独立测试实例。
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
