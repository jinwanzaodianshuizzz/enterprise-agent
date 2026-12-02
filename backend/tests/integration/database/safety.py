"""数据库测试的**安全护栏判定逻辑**（纯函数，无连接、无副作用）。

为什么要单独抽出：

* 护栏是「会不会误伤开发库 / 生产库」的最后一道闸，必须**可单测** ——
  埋在 ``conftest.py`` 里的逻辑只能靠真的连库来验证，而验证护栏本身
  恰恰**不该**去连库。
* conftest 只负责「把判定结果翻译成 pytest 的失败 / 跳过」，
  判定规则集中在这里，便于审阅与复用。

判定分四层（对应 Skill §6.1「危险操作的护栏」）：

1. **目标实例断言** —— 管理库连接默认只允许指向本机；远端需显式授权。
2. **管理库身份断言** —— 连接目标必须是 PostgreSQL 的**管理库**
   （``postgres`` / ``template1``），不能是业务库。
3. **破坏性脚本授权** —— 执行重置类脚本需单独授权。
4. **删除对象白名单** —— 只允许删除本次会话自己创建、且带固定前缀的库。

任何一条不满足都抛 :class:`SafetyViolationError`，由调用方决定是**失败**还是跳过。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

#: 允许作为「管理库」连接目标的库名 —— PostgreSQL 的保留管理库。
#: 连到业务库意味着连接串配错了（把开发库当成了管理库），必须拒绝。
MANAGEMENT_DATABASES = frozenset({"postgres", "template1"})

#: 允许作为「测试库」连接目标的库名 —— 测试专用保留库名。
#: 开发库 / 生产库的名字由部署方自定，无法穷举，因此改为**白名单**：
#: 只有名字明确带测试语义的库才允许作为测试目标。
TEST_DATABASE_NAME_PATTERN = re.compile(r"^(ea_test_|.*_test$|^test_)")

#: 本机地址白名单 —— 测试只允许连本机的独立测试实例。
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class SafetyViolationError(Exception):
    """护栏判定不通过。

    携带 ``code`` 便于调用方做分支处理（如「远端未授权」与「库名不对」
    需要给出不同的补救指引）。
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class AdminTarget:
    """管理库连接目标的解析结果。"""

    host: str
    port: int | None
    database: str
    is_local: bool

    @property
    def endpoint(self) -> str:
        """可安全展示的端点（**不含口令**）。"""
        port = f":{self.port}" if self.port else ""
        return f"{self.host}{port}/{self.database}"


def parse_admin_target(database_url: str) -> AdminTarget:
    """解析管理库连接串。

    :raises SafetyViolationError: 连接串为空、协议不对、缺少主机或库名。
    """
    if not database_url or not database_url.strip():
        raise SafetyViolationError(
            "admin_url_missing",
            "管理库连接串为空。请显式设置 EA_TEST_ADMIN_DATABASE_URL 指向**专用测试实例**的"
            "管理库（缺省值为 deploy/compose/compose.test.yaml 起的本机测试实例）。",
        )

    try:
        parsed = urlparse(database_url)
    except ValueError as exc:  # pragma: no cover - 非 URL 形态
        raise SafetyViolationError("admin_url_unparsable", f"管理库连接串无法解析：{exc}") from exc

    if parsed.scheme not in {"postgresql", "postgres"}:
        raise SafetyViolationError(
            "admin_url_scheme",
            f"管理库连接串协议必须为 postgresql://，实际为 {parsed.scheme!r}。",
        )

    host = parsed.hostname or ""
    if not host:
        raise SafetyViolationError(
            "admin_url_host_missing",
            "管理库连接串缺少主机名。测试不接受隐式使用本机默认 socket 连接 —— "
            "那会连到不可预期的实例。",
        )

    database = (parsed.path or "").lstrip("/")
    if not database:
        raise SafetyViolationError(
            "admin_url_database_missing",
            "管理库连接串缺少数据库名。请指向 PostgreSQL 管理库 postgres。",
        )

    return AdminTarget(
        host=host,
        port=parsed.port,
        database=database,
        is_local=host in LOCAL_HOSTS,
    )


def check_admin_target(
    database_url: str,
    *,
    allow_nonlocal: bool,
) -> AdminTarget:
    """校验管理库连接目标是否可以安全地建库 / 删库。

    :param allow_nonlocal: 是否已获授权指向非本机实例
        （``EA_TEST_ALLOW_NONLOCAL_ADMIN=1``）。
    :raises SafetyViolationError: 不满足安全条件。
    """
    target = parse_admin_target(database_url)

    if not target.is_local and not allow_nonlocal:
        raise SafetyViolationError(
            "admin_target_nonlocal",
            f"管理库连接指向非本机地址 {target.host!r}，已拒绝执行。\n"
            "本套件会建库、删库并执行破坏性脚本，绝不能作用在开发库 / 生产库上。\n"
            "若确认目标就是隔离的测试实例，请设置 EA_TEST_ALLOW_NONLOCAL_ADMIN=1 后重跑。",
        )

    if target.database not in MANAGEMENT_DATABASES:
        raise SafetyViolationError(
            "admin_target_not_management_db",
            f"管理库连接的目标库是 {target.database!r}，不在允许的管理库名单 "
            f"{sorted(MANAGEMENT_DATABASES)} 内。\n"
            "测试套件需要的是 PostgreSQL 管理库（用于 CREATE/DROP DATABASE）；"
            "把业务库当管理库说明连接串配错了。",
        )

    return target


def check_destructive_allowed(
    target: AdminTarget,
    *,
    allow_nonlocal_admin: bool,
    allow_destructive: bool,
) -> bool:
    """是否允许在本实例上执行破坏性脚本（重置库结构等）。

    本机实例默认允许 —— 它是 compose 起的独立测试实例，数据在 tmpfs 上，
    容器销毁即消失；远端实例必须额外显式授权。

    :raises SafetyViolationError: 远端实例且未授权。
    """
    if target.is_local:
        return True
    if allow_nonlocal_admin and allow_destructive:
        return True
    raise SafetyViolationError(
        "destructive_not_allowed",
        f"在非本机实例（{target.endpoint}）上执行破坏性脚本需要额外显式设置 "
        "EA_TEST_ALLOW_DESTRUCTIVE=1。",
    )


def check_database_name(name: str, *, prefix: str, known: frozenset[str] | set[str]) -> None:
    """校验待删除的库名是「本次会话自己创建的测试库」。

    两道校验：

    1. 名字带固定前缀（``ea_test_``）—— 挡掉一切非测试库；
    2. 名字在**本次会话已创建集合**里 —— 挡掉「前缀碰巧对上但不是我建的」。

    :raises SafetyViolationError: 不满足安全条件。
    """
    if not name.startswith(prefix):
        raise SafetyViolationError(
            "database_name_prefix",
            f"拒绝删除非测试库：{name!r}（必须以 {prefix!r} 开头）。",
        )
    if name not in known:
        raise SafetyViolationError(
            "database_name_unknown",
            f"拒绝删除本次会话未创建的库：{name!r}。",
        )


def is_test_database_name(name: str) -> bool:
    """库名是否明确带测试语义（用于「作为测试目标」的宽松校验）。"""
    return bool(TEST_DATABASE_NAME_PATTERN.match(name))
