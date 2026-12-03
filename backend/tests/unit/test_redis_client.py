"""Redis URL 解析与连接池创建的单元测试。

（Phase 0.5D-01 · EA-05D01-T03 · Issue #30）

覆盖：URL 的各种形态（标准 / 带口令 / 百分号编码 / TLS / 非法形态）、
连接池参数组装、以及**「构造后未建立连接」**这条惰性连接保证。

**不建连**：本文件全程不连接任何 Redis 实例 ——
解析与建池是纯逻辑，真实往返在 ``tests/integration/redis/`` 里验证。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from redis.asyncio.connection import Connection, SSLConnection

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.redaction import redact_connection_url
from enterprise_agent.infrastructure.redis.client import (
    RedisConfigurationError,
    create_redis_client,
    parse_redis_url,
)

pytestmark = pytest.mark.unit


# --------------------------------------------------------------------------------------
# URL 解析
# --------------------------------------------------------------------------------------


def test_解析标准连接串() -> None:
    """标准形态 ``redis://host:port/db`` 被正确拆解。"""
    端点 = parse_redis_url("redis://127.0.0.1:6379/2")

    assert 端点.host == "127.0.0.1"
    assert 端点.port == 6379
    assert 端点.db == 2
    assert 端点.password is None
    assert 端点.tls is False


def test_解析带口令的连接串() -> None:
    """口令被拆出，且**不出现在端点的其余部分**。"""
    端点 = parse_redis_url("redis://:s3cr3t@127.0.0.1:6379/0")

    assert 端点.password == "s3cr3t"
    assert 端点.host == "127.0.0.1"


def test_解析百分号编码的口令() -> None:
    """口令做百分号解码（``%40`` → ``@``）—— 与数据库连接串口径一致。"""
    端点 = parse_redis_url("redis://:p%40ss%3Aword@127.0.0.1:6379/0")

    assert 端点.password == "p@ss:word"


def test_解析TLS连接串() -> None:
    """``rediss://`` 标记为 TLS。"""
    端点 = parse_redis_url("rediss://127.0.0.1:6379/0")

    assert 端点.tls is True
    assert 端点.host == "127.0.0.1"


def test_缺省端口与库号() -> None:
    """未写端口 → 6379；未写库号 → 0。"""
    端点 = parse_redis_url("redis://127.0.0.1")

    assert 端点.port == 6379
    assert 端点.db == 0


def test_拒绝非法协议() -> None:
    """非 redis / rediss 协议 → 配置错误。"""
    with pytest.raises(RedisConfigurationError):
        parse_redis_url("http://127.0.0.1:6379/0")


def test_拒绝非法端口() -> None:
    """端口越界 → 配置错误。"""
    with pytest.raises(RedisConfigurationError):
        parse_redis_url("redis://127.0.0.1:99999/0")


def test_端口越界的错误文本指明是端口问题() -> None:
    """端口越界的错误文本**说清是端口**、并给出实际值。

    **为什么不接受 CPython 的通用措辞**：``urlsplit`` 的 ``.port`` 属性
    在端口越界时抛 ``ValueError("Port out of range 0-65535")`` ——
    文本里既没有连接串也没有具体值，排障时看不出是哪个端口写错了。
    """
    with pytest.raises(RedisConfigurationError) as 异常:
        parse_redis_url("redis://127.0.0.1:99999/0")

    文本 = str(异常.value)
    assert "端口" in 文本
    assert "99999" in 文本


def test_非数字端口被拒且错误文本可区分() -> None:
    """端口不是整数 → 明确说「不是整数」，与「越界」**可区分**。

    两类端口错误此前都落进 urlsplit 的同一个 ``ValueError`` ——
    运维看不出是打错了字符还是写大了数值。
    """
    with pytest.raises(RedisConfigurationError) as 异常:
        parse_redis_url("redis://127.0.0.1:notaport/0")

    文本 = str(异常.value)
    assert "不是整数" in 文本
    assert "notaport" in 文本


def test_端口为0被拒() -> None:
    """端口 0 无效（``0 <= port`` 是合法 TCP 端口，但 Redis 端口不允许）。

    端口范围是 ``1..65535`` —— 0 不在其中。
    """
    with pytest.raises(RedisConfigurationError) as 异常:
        parse_redis_url("redis://127.0.0.1:0/0")

    assert "端口" in str(异常.value)


def test_空端口按缺省处理() -> None:
    """``redis://host:`` → 端口视为未指定 → 走默认端口。

    与 ``urlsplit`` 的 ``.port`` 语义一致（``host:`` → ``None``）。
    """
    端点 = parse_redis_url("redis://127.0.0.1:/0")

    assert 端点.port == 6379


def test_IPv6字面量的端口正确解析() -> None:
    """``redis://[::1]:6379/0`` → 主机 ``::1``、端口 6379。

    IPv6 字面量带方括号 —— 端口的切分必须按**最后一个** ``]`` 之后的
    冒号，而不是按第一个冒号。
    """
    端点 = parse_redis_url("redis://[::1]:6379/0")

    assert 端点.host == "::1"
    assert 端点.port == 6379


def test_IPv6字面量无端口走缺省() -> None:
    """``redis://[::1]/0`` → 端口缺省 6379。"""
    端点 = parse_redis_url("redis://[::1]/0")

    assert 端点.host == "::1"
    assert 端点.port == 6379


def test_带口令的连接串端口解析正确() -> None:
    """口令里含 ``:``（未编码）时，端口仍解析正确。

    口令形如 ``:p:w@host:6379`` —— userinfo 必须按**最后一个** ``@``
    切掉，否则端口会从口令里被切错。
    """
    端点 = parse_redis_url("redis://:p:w@127.0.0.1:6379/0")

    assert 端点.port == 6379
    assert 端点.password == "p:w"


def test_拒绝非法库号() -> None:
    """库号不是整数 / 越界 → 配置错误。"""
    with pytest.raises(RedisConfigurationError):
        parse_redis_url("redis://127.0.0.1:6379/abc")
    with pytest.raises(RedisConfigurationError):
        parse_redis_url("redis://127.0.0.1:6379/16")


def test_拒绝缺主机名() -> None:
    """缺主机名 → 配置错误。"""
    with pytest.raises(RedisConfigurationError):
        parse_redis_url("redis://:口令@/0")


def test_拒绝ACL用户名形态() -> None:
    """``redis://user:口令@host`` → 明确拒绝，不静默丢弃用户名凭据。"""
    with pytest.raises(RedisConfigurationError):
        parse_redis_url("redis://someone:口令@127.0.0.1:6379/0")


def test_拒绝空连接串() -> None:
    """空串 → 配置错误。"""
    with pytest.raises(RedisConfigurationError):
        parse_redis_url("   ")


def test_拒绝带query的连接串() -> None:
    """**带 query 字符串的连接串一律拒绝** —— 不静默忽略。

    静默忽略是最坏的一种处理：运维写 ``?db=5`` 会被无声地连到 db 0，
    业务数据落错库且无人察觉。库号写在路径里（``/16``）会报错，
    写在 query 里却不报错 —— 同一个语义错误，两种相反的处理方式。
    """
    with pytest.raises(RedisConfigurationError):
        parse_redis_url("redis://127.0.0.1:6379?db=5")


def test_拒绝query的错误文本不含query内容() -> None:
    """拒绝 query 的错误文本**不回显 query 内容** —— query 里可能夹带凭据。"""
    with pytest.raises(RedisConfigurationError) as 异常:
        parse_redis_url("redis://127.0.0.1:6379?password=绝密口令")

    assert "绝密口令" not in str(异常.value)


def test_拒绝query在配置校验期同样生效() -> None:
    """``Settings`` 校验与建客户端共用同一份口径 —— query 在启动期即被拒。"""
    with pytest.raises(ValidationError):
        Settings(redis_url="redis://127.0.0.1:6379?db=5")


def test_异常信息不含口令() -> None:
    """配置错误的文本里**不出现口令** —— 异常会进日志。"""
    with pytest.raises(RedisConfigurationError) as 异常:
        parse_redis_url("redis://:绝密口令@127.0.0.1:6379/99")

    assert "绝密口令" not in str(异常.value)


def test_端点repr不含口令() -> None:
    """端点对象的 ``repr()`` **不含明文口令**。

    端点对象会被写进日志与异常上下文 —— ``repr`` 带口令即违反
    ``CLAUDE.md`` §4 红线 11 / 14。口令以 ``***`` 占位。
    """
    端点 = parse_redis_url("redis://:绝密口令@127.0.0.1:6379/0")

    assert "绝密口令" not in repr(端点)
    assert "***" in repr(端点)


def test_端点repr在无口令时不加占位() -> None:
    """无口令时 ``repr`` 不出现 ``***`` —— 占位只表示「有口令」。"""
    端点 = parse_redis_url("redis://127.0.0.1:6379/0")

    assert "***" not in repr(端点)


def test_连接串脱敏() -> None:
    """脱敏后的连接串**不含明文口令**，但保留主机 / 端口 / 库号。"""
    脱敏 = redact_connection_url("redis://:绝密口令@127.0.0.1:16379/2")

    assert "绝密口令" not in 脱敏
    assert "127.0.0.1" in 脱敏
    assert "16379" in 脱敏
    assert "/2" in 脱敏
    assert "***" in 脱敏


def test_无口令连接串的脱敏() -> None:
    """无口令的连接串脱敏后仍可用（不含多余的 ``@``）。"""
    脱敏 = redact_connection_url("redis://127.0.0.1:16379/0")

    assert 脱敏 == "redis://127.0.0.1:16379/0"


def test_IPv6地址的脱敏() -> None:
    """IPv6 字面量加方括号 —— 否则拼出来的连接串是坏的。"""
    脱敏 = redact_connection_url("redis://:绝密口令@[::1]:16379/0")

    assert "绝密口令" not in 脱敏
    assert "[::1]" in 脱敏
    assert ":16379" in 脱敏


def test_非法端口的脱敏返回兜底串() -> None:
    """端口非法时返回**兜底串**，而不是抛裸 ``ValueError``。

    ``urlsplit`` 本身不校验端口 —— 是**访问 ``.port`` 属性时**才抛
    ``ValueError``。因此端口读取必须与 ``urlsplit`` 放在同一个
    ``try`` 里，否则兜底分支拦不住它。

    这是「安全诊断出口」：调用方不该因为一个写错的端口就拿到异常，
    更不该拿到含明文口令的原文。
    """
    assert redact_connection_url("redis://:绝密口令@127.0.0.1:99999/0") == "<无法脱敏的连接串>"
    assert redact_connection_url("redis://:绝密口令@127.0.0.1:notaport/0") == "<无法脱敏的连接串>"


def test_非法端口的脱敏不泄露口令() -> None:
    """兜底路径**不回显原文** —— 原文可能带口令。"""
    脱敏 = redact_connection_url("redis://:绝密口令@127.0.0.1:99999/0")

    assert "绝密口令" not in 脱敏


def test_连接池repr不含口令() -> None:
    """连接池的 ``repr()`` **不含明文口令**。

    redis-py 原生的 ``ConnectionPool.__repr__`` 直接把 ``connection_kwargs``
    拼进字符串 —— 实测输出含 ``password=明文口令``；
    ``Redis.__repr__`` 又内嵌池的 repr，同样泄露。
    """
    配置 = Settings(redis_url="redis://:绝密口令@127.0.0.1:16379/0")

    连接池, 客户端 = create_redis_client(配置)

    assert "绝密口令" not in repr(连接池)
    assert "***" in repr(连接池)
    assert "绝密口令" not in repr(客户端)


def test_连接池repr保留非机密参数() -> None:
    """脱敏只动口令 —— 主机 / 端口 / 库号等诊断信息仍在。"""
    配置 = Settings(redis_url="redis://:绝密口令@127.0.0.1:16379/2")

    连接池, _ = create_redis_client(配置)

    表示 = repr(连接池)
    assert "127.0.0.1" in 表示
    assert "16379" in 表示


def test_连接池repr掩码所有凭据型参数() -> None:
    """掩码按**键集合**生效，不只认 ``password``。

    ``connection_kwargs`` 是 redis-py 的可扩展字典 ——
    ``username`` / ``ssl_password`` / ``credential_provider`` 同样是
    凭据型参数。只认字面量 ``'password'`` 的话，
    「新增一个凭据参数」就等于「新增一处明文泄露点」。
    """
    配置 = Settings(redis_url="redis://:绝密口令@127.0.0.1:16379/0")

    连接池, _ = create_redis_client(配置)
    # 模拟「将来往连接参数里加了一个凭据型字段」。
    连接池.connection_kwargs["username"] = "绝密用户名"
    连接池.connection_kwargs["ssl_password"] = "绝密SSL口令"

    表示 = repr(连接池)

    assert "绝密用户名" not in 表示
    assert "绝密SSL口令" not in 表示
    assert "***" in 表示


# --------------------------------------------------------------------------------------
# 连接池与客户端
# --------------------------------------------------------------------------------------


def test_未配置连接串时创建客户端失败() -> None:
    """未配置 ``EA_REDIS_URL`` → 明确失败，不静默返回空客户端。"""
    with pytest.raises(RedisConfigurationError):
        create_redis_client(Settings())


def test_连接池参数按配置组装() -> None:
    """连接池参数取自配置，且 ``decode_responses`` 显式为真。"""
    配置 = Settings(
        redis_url="redis://:s3cr3t@127.0.0.1:16379/3",
        redis_max_connections=7,
        redis_socket_connect_timeout=1.5,
        redis_socket_timeout=2.5,
        redis_health_check_interval=11,
    )

    连接池, _ = create_redis_client(配置)

    assert 连接池.connection_kwargs["host"] == "127.0.0.1"
    assert 连接池.connection_kwargs["port"] == 16379
    assert 连接池.connection_kwargs["db"] == 3
    assert 连接池.connection_kwargs["password"] == "s3cr3t"
    assert 连接池.connection_kwargs["decode_responses"] is True
    assert 连接池.connection_kwargs["socket_connect_timeout"] == 1.5
    assert 连接池.connection_kwargs["socket_timeout"] == 2.5
    assert 连接池.connection_kwargs["health_check_interval"] == 11
    assert 连接池.max_connections == 7


def test_TLS连接串使用SSL连接类() -> None:
    """``rediss://`` → 连接类切换为 ``SSLConnection``。"""
    配置 = Settings(redis_url="rediss://127.0.0.1:6379/0")

    连接池, _ = create_redis_client(配置)

    assert 连接池.connection_class is SSLConnection


def test_构造客户端不建立连接(monkeypatch: pytest.MonkeyPatch) -> None:
    """**惰性连接**：创建池与客户端不建立任何 TCP 连接。

    判定只依赖 redis-py 的**公开**方法 ``Connection.connect`` ——
    不碰任何私有字段。
    """
    建立次数 = 0
    原方法 = Connection.connect

    async def _计数连接(self: Connection) -> None:
        nonlocal 建立次数
        建立次数 += 1
        await 原方法(self)

    monkeypatch.setattr(Connection, "connect", _计数连接)

    配置 = Settings(redis_url="redis://:s3cr3t@127.0.0.1:16379/0")
    连接池, 客户端 = create_redis_client(配置)

    assert 建立次数 == 0, "构造阶段建立了连接 —— 惰性连接保证被破坏"
    assert 客户端.connection_pool is 连接池
