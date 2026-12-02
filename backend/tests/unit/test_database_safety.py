"""数据库测试安全护栏的单元测试。

护栏是「会不会误伤开发库 / 生产库」的最后一道闸，必须**能独立验证** ——
而验证护栏本身恰恰**不该去连库**。因此判定逻辑抽成纯函数
（:mod:`tests.integration.database.safety`），这里直接单测。

覆盖四层护栏：

1. 目标实例断言（本机 / 远端授权）；
2. 管理库身份断言（必须是 postgres / template1，不能是业务库）；
3. 破坏性脚本授权；
4. 删除对象白名单（前缀 + 本次会话创建集合）。
"""

from __future__ import annotations

import pytest

from ..integration.database.safety import (
    MANAGEMENT_DATABASES,
    SafetyViolationError,
    check_admin_target,
    check_database_name,
    check_destructive_allowed,
    is_test_database_name,
    parse_admin_target,
)

pytestmark = pytest.mark.unit

#: 指向本机测试实例的管理库连接串。
本地管理库 = "postgresql://ea_test:testpass@127.0.0.1:15432/postgres"

#: 指向远端实例的管理库连接串。
远端管理库 = "postgresql://ea_test:testpass@db.internal.example:5432/postgres"


# --------------------------------------------------------------------------------------
# 连接串解析
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "连接串",
    [
        pytest.param("", id="空串"),
        pytest.param("   ", id="空白串"),
    ],
)
def test_空连接串被拒绝(连接串: str) -> None:
    """缺少测试数据库配置时必须**明确失败**，不能退化成猜测连接。"""
    with pytest.raises(SafetyViolationError) as excinfo:
        parse_admin_target(连接串)
    assert excinfo.value.code == "admin_url_missing"


@pytest.mark.parametrize(
    ("连接串", "期望码"),
    [
        pytest.param("mysql://host/db", "admin_url_scheme", id="协议不对"),
        pytest.param("postgresql:///postgres", "admin_url_host_missing", id="缺主机"),
        pytest.param("postgresql://host", "admin_url_database_missing", id="缺库名"),
    ],
)
def test_非法连接串被拒绝(连接串: str, 期望码: str) -> None:
    """结构不合法的连接串必须带明确错误码，便于定位。"""
    with pytest.raises(SafetyViolationError) as excinfo:
        parse_admin_target(连接串)
    assert excinfo.value.code == 期望码


def test_合法连接串能解析出端点() -> None:
    """解析结果应包含主机 / 端口 / 库名，且不含口令。"""
    target = parse_admin_target(本地管理库)
    assert target.host == "127.0.0.1"
    assert target.port == 15432
    assert target.database == "postgres"
    assert target.is_local is True
    assert "testpass" not in target.endpoint


# --------------------------------------------------------------------------------------
# 目标实例断言
# --------------------------------------------------------------------------------------


def test_本机目标无需授权() -> None:
    """本机测试实例是默认允许的目标。"""
    target = check_admin_target(本地管理库, allow_nonlocal=False)
    assert target.is_local is True


def test_远端目标未授权时被拒绝() -> None:
    """远端实例必须显式授权 —— 误配时绝不能在别人服务器上建库删库。"""
    with pytest.raises(SafetyViolationError) as excinfo:
        check_admin_target(远端管理库, allow_nonlocal=False)
    assert excinfo.value.code == "admin_target_nonlocal"


def test_远端目标授权后放行() -> None:
    """显式授权后远端目标放行。"""
    target = check_admin_target(远端管理库, allow_nonlocal=True)
    assert target.is_local is False


def test_业务库不能充当管理库() -> None:
    """连接目标必须是 PostgreSQL 管理库 —— 业务库说明连接串配错了。"""
    with pytest.raises(SafetyViolationError) as excinfo:
        check_admin_target("postgresql://ea_test@127.0.0.1:15432/enterprise", allow_nonlocal=False)
    assert excinfo.value.code == "admin_target_not_management_db"


def test_管理库白名单只含保留库名() -> None:
    """白名单的取值本身就是 PostgreSQL 的保留管理库，不含业务库。"""
    assert {"postgres", "template1"} == MANAGEMENT_DATABASES


# --------------------------------------------------------------------------------------
# 破坏性脚本授权
# --------------------------------------------------------------------------------------


def test_本机实例默认可执行破坏性脚本() -> None:
    """本机 compose 测试实例数据在 tmpfs 上，默认允许。"""
    target = check_admin_target(本地管理库, allow_nonlocal=False)
    assert check_destructive_allowed(
        target, allow_nonlocal_admin=False, allow_destructive=False
    ) is True


def test_远端实例执行破坏性脚本需额外授权() -> None:
    """远端实例即便通过了连接断言，执行破坏性脚本仍需单独授权。"""
    target = check_admin_target(远端管理库, allow_nonlocal=True)
    with pytest.raises(SafetyViolationError) as excinfo:
        check_destructive_allowed(target, allow_nonlocal_admin=True, allow_destructive=False)
    assert excinfo.value.code == "destructive_not_allowed"


def test_远端实例双重授权后可执行破坏性脚本() -> None:
    """两项授权齐备时放行。"""
    target = check_admin_target(远端管理库, allow_nonlocal=True)
    assert (
        check_destructive_allowed(target, allow_nonlocal_admin=True, allow_destructive=True) is True
    )


# --------------------------------------------------------------------------------------
# 删除对象白名单
# --------------------------------------------------------------------------------------


def test_删除前缀不符的库被拒绝() -> None:
    """前缀校验挡掉一切非测试库。"""
    with pytest.raises(SafetyViolationError) as excinfo:
        check_database_name("enterprise_dev", prefix="ea_test_", known=set())
    assert excinfo.value.code == "database_name_prefix"


def test_删除本次会话未创建的库被拒绝() -> None:
    """即使前缀对上了，不是本次会话建的也不许删。"""
    with pytest.raises(SafetyViolationError) as excinfo:
        check_database_name("ea_test_deadbeef", prefix="ea_test_", known=set())
    assert excinfo.value.code == "database_name_unknown"


def test_删除本次会话创建的库放行() -> None:
    """本次会话自己建、带正确前缀的库可以删。"""
    check_database_name(
        "ea_test_abc123", prefix="ea_test_", known={"ea_test_abc123"}
    )


# --------------------------------------------------------------------------------------
# 测试库名识别
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("库名", "期望"),
    [
        pytest.param("ea_test_abc", True, id="ea_test前缀"),
        pytest.param("enterprise_test", True, id="test后缀"),
        pytest.param("test_enterprise", True, id="test前缀"),
        pytest.param("enterprise", False, id="普通业务库"),
        pytest.param("postgres", False, id="管理库"),
    ],
)
def test_测试库名识别(库名: str, 期望: bool) -> None:
    """库名是否带测试语义，按白名单规则判定。"""
    assert is_test_database_name(库名) is 期望
