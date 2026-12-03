"""Redis URL 解析、连接池与客户端创建（Infrastructure Layer）。

（Phase 0.5D-01 · EA-05D01-T03 · Issue #30）

**职责边界**：本模块只负责「怎么连」—— URL 拆解、连接参数组装、连接池与
客户端创建。**不含任何业务语义**：不封装 Key-Value 读写、不建缓存抽象
（Spec D3 / D5）。

**为什么不用 ``Redis.from_url()``**（Spec D3）：``from_url`` 会把整条连接串
原样存进连接池的 kwargs —— 口令因此出现在一个「以连接串形式流转的对象」里。
显式拆解后由我们自己组装连接参数，口令只作为 ``password`` 字段存在，
scheme / 端口 / 库号的合法性校验也能在配置层一次性做完。

**惰性连接**：创建连接池与客户端**不建立 TCP 连接**，第一次执行命令时才连接
（与 ADR-0022 D3 对数据库的裁决同构：基础设施故障不被放大成接入层故障）。

**``decode_responses=True`` 是显式声明的**：不依赖 redis-py 的版本默认值。
返回 ``str`` 而非 ``bytes``，与 FastAPI JSON 响应与前端直接消费一致。
**已知取舍**：后续若要存二进制值（文档原件、embedding 向量）需显式 ``encode``。

**不配置重试参数**（Spec D1）：redis-py 的重试参数语义在 5.x / 6.x 之间有变化，
配置它等于把易漂移的默认值固化进代码。超时以 ``socket_connect_timeout`` /
``socket_timeout`` 表达；业务级重试留给 Tool Executor 的统一错误契约
（``CLAUDE.md`` §5.6 的 ``retryable`` 语义）。

**与 ``Settings`` 的依赖方向**：本模块在**类型检查期**引用 ``Settings``
（``TYPE_CHECKING`` 块），而 ``Settings`` 在运行期引用本模块的
:func:`parse_redis_url` —— 这样配置层与连接层共用**同一份**校验口径，
又不产生运行期循环导入。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlsplit

from redis.asyncio import ConnectionPool, Redis
from redis.asyncio.connection import SSLConnection

if TYPE_CHECKING:
    from enterprise_agent.infrastructure.config.settings import Settings

#: ``Redis`` 在本模块**重新导出**（``__all__`` 中登记）——
#:
#: 业务层（``application`` / ``runtime`` / ``harness``）需要标注客户端类型时，
#: 必须**经由本模块**引用（``from enterprise_agent.infrastructure.redis.client
#: import Redis``），不得直接 ``import redis`` ——
#: Redis SDK 的 import 归属只允许出现在基础设施层（架构守卫，见 Issue #35）。
#: 直接 import SDK 会让业务包重新长出「自己连 Redis」的路径。

#: ``EA_REDIS_URL`` 允许的协议前缀。
ALLOWED_REDIS_SCHEMES = frozenset({"redis", "rediss"})

#: 未显式指定端口时的默认端口。
DEFAULT_REDIS_PORT = 6379

#: Redis 默认 16 个库（``0..15``）—— 越界在配置期就拒绝。
MAX_REDIS_DB_INDEX = 15

#: 连接参数里**可能承载凭据**的键 —— ``repr`` 时一律以 ``***`` 占位。
#:
#: **为什么按「键集合」而不是单个字面量**：``connection_kwargs`` 是
#: redis-py 的**可扩展**字典 —— 除 ``password`` 外还有 ``username`` /
#: ``ssl_password`` / ``credential_provider`` 等凭据型参数。
#: 只按字面量 ``'password'`` 掩码，等于把「新增一个凭据参数」变成
#: 「新增一处明文泄露点」——而池的 ``repr`` 是这条防线上**唯一**的
#: 可打印形态防线。
敏感连接参数 = frozenset(
    {"password", "username", "ssl_password", "credential_provider"}
)


class RedisConfigurationError(ValueError):
    """Redis 连接配置非法。

    属于**配置错误**（进程级），不是运行期错误 —— 连接串写错时应当在
    启动阶段就暴露，而不是等到第一次命令。
    """


class RedactedConnectionPool(ConnectionPool):
    """连接池 —— ``repr()`` **不泄露口令**。

    **为什么需要它**：redis-py 的 ``ConnectionPool.__repr__`` 直接把
    ``connection_kwargs`` 拼进字符串，而连接参数里含**明文口令** ——
    实测 ``repr(pool)`` 输出 ``...password=明文口令...``，
    ``repr(client)`` 又内嵌 ``repr(pool)``，同样泄露。
    一次 ``logger.debug("pool=%s", pool)`` 就能把口令写进日志
    （``CLAUDE.md`` §4 红线 11 / 14）。

    **它不是客户端包装类**：不代理任何 redis-py API，只是把
    ``__repr__`` 换成脱敏版本 —— 与 ``DatabaseResource.redacted_url()``
    同构的「安全诊断出口」。

    **口令仍在 ``connection_kwargs`` 里**（AUTH 需要它）—— 本类只保证
    **可打印形态**不含明文，不改变连接行为。

    **掩码按「键集合」而非单个字面量** —— 见 :data:`敏感连接参数`：
    只认 ``'password'`` 的话，将来往连接参数里加任何一个凭据型字段
    （``username`` / ``ssl_password`` / ``credential_provider``），
    都会变成一处新的明文泄露点。
    """

    def __repr__(self) -> str:
        """返回**不含明文凭据**的表示。"""
        pieces = ", ".join(
            f"{key}={'***' if key in 敏感连接参数 and value else value!r}"
            for key, value in self.connection_kwargs.items()
        )
        return f"<{self.__class__.__module__}.{self.__class__.__name__}({pieces})>"


@dataclass(frozen=True)
class RedisEndpoint:
    """从 ``EA_REDIS_URL`` 拆出的连接端点。

    **口令只以本字段存在** —— 端点对象不会携带原始连接串。

    **口令不参与 ``repr()``**：本对象的 repr 可能被写进日志与异常上下文，
    若带上明文口令即违反 ``CLAUDE.md`` §4 红线 11 / 14。
    ``repr`` 里口令以 ``***`` 占位。
    """

    host: str
    port: int
    db: int
    password: str | None
    tls: bool

    def __repr__(self) -> str:
        """返回**不含明文口令**的表示。

        口令以 ``***`` 占位 —— 只说明「有口令」，不泄露内容。
        """
        return (
            f"RedisEndpoint(host={self.host!r}, port={self.port!r}, "
            f"db={self.db!r}, password={'***' if self.password else None!r}, "
            f"tls={self.tls!r})"
        )


def parse_redis_url(url: str) -> RedisEndpoint:
    """把 ``EA_REDIS_URL`` 拆成连接端点。

    支持的形态：``redis://[:口令@]host[:port][/db]`` 与 ``rediss://``
    （TLS）。口令做百分号解码（``%40`` → ``@``）。

    **带 query 字符串的连接串一律拒绝**：本工程把连接参数表达为独立的
    ``EA_REDIS_*`` 配置项（ADR-0024 D2），URL 的 query 段**不被支持**。
    静默忽略 query 是最坏的一种处理 —— 运维写 ``?db=5`` 会被无声地
    连到 db 0，业务数据落错库且无人察觉。宁可启动期直接拒绝。

    :param url: 原始连接串。
    :raises RedisConfigurationError: 协议 / 主机 / 端口 / 库号 / query 非法。
    """
    raw = url.strip()
    if not raw:
        raise RedisConfigurationError("EA_REDIS_URL 为空")

    try:
        parts = urlsplit(raw)
    except ValueError as exc:
        # urlsplit 本身只在 IPv6 字面量畸形时抛 ValueError
        raise RedisConfigurationError(f"EA_REDIS_URL 不是合法的连接串: {exc}") from exc

    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_REDIS_SCHEMES:
        raise RedisConfigurationError(
            f"EA_REDIS_URL 只支持 redis / rediss 协议，收到: {scheme or '（空）'}"
        )
    if parts.query:
        # **明确拒绝，而不是静默忽略** —— 静默降级会把配置错误
        # 变成运行期的怪异行为（连到错误的库 / 用了错误的凭据）。
        #
        # **错误文本不回显 query 内容** —— query 里可能夹带凭据
        # （``?password=...``），回显即泄露。
        raise RedisConfigurationError(
            "EA_REDIS_URL 不支持 query 参数 —— "
            "连接参数一律用独立的 EA_REDIS_* 配置项表达"
            "（请删除连接串中的 ?... 部分）"
        )

    host = parts.hostname
    if not host:
        raise RedisConfigurationError("EA_REDIS_URL 缺少主机名")

    # **端口自己解析，不用 ``parts.port``** —— urlsplit 的 ``.port`` 属性在
    # 端口越界 / 非数字时抛 ``ValueError``，错误文本是 CPython 的通用措辞
    # （"Port out of range 0-65535"），排障时看不出是哪个连接串的问题。
    # 自己取出端口**文本**后再校验，才能给出「端口不是整数」与
    # 「端口超出 1..65535」两种**可区分**的错误。
    port = _parse_port(_extract_port_text(parts.netloc))

    if parts.username:
        # ACL 用户名不在本阶段的支持范围 —— 与其静默丢弃凭据，不如直接拒绝。
        raise RedisConfigurationError(
            "EA_REDIS_URL 不支持 ACL 用户名形态（redis://user:口令@host）—— "
            "本工程只使用口令认证"
        )

    raw_password = parts.password
    return RedisEndpoint(
        host=host,
        port=port,
        db=_parse_db_index(parts.path),
        password=unquote(raw_password) if raw_password else None,
        tls=scheme == "rediss",
    )


def _extract_port_text(netloc: str) -> str | None:
    """从 ``netloc`` 里取出**端口文本**（未校验取值）。

    ``netloc`` 形如 ``[:口令@]host[:port]``；IPv6 字面量带方括号
    （``[::1]:6379``）。**未指定端口**返回 ``None``；
    **写了但为空**（``host:``）同样按「未指定」处理 —— 与 ``urlsplit``
    的 ``.port`` 语义一致。

    **口令里可能有 ``:``**（未编码的密码）—— 因此必须先按**最后一个
    ``@``** 切掉 userinfo，再谈端口。
    """
    # 去掉 userinfo（口令 / 用户名）：以**最后一个** ``@`` 为界。
    host_part = netloc.rpartition("@")[2]
    if host_part.startswith("["):
        # IPv6 字面量：[::1]:6379
        bracket = host_part.find("]")
        if bracket < 0:
            return None
        remainder = host_part[bracket + 1 :]
        if not remainder.startswith(":"):
            return None
        return remainder[1:]
    if ":" not in host_part:
        return None
    return host_part.rsplit(":", 1)[1]


def _parse_port(port_text: str | None) -> int:
    """把端口**文本**解析成端口号。

    :param port_text: 端口文本；``None`` 表示未指定。
    :raises RedisConfigurationError: 端口不是整数，或超出 ``1..65535``。
    """
    if port_text is None or not port_text:
        return DEFAULT_REDIS_PORT
    if not port_text.isdigit():
        raise RedisConfigurationError(f"EA_REDIS_URL 端口不是整数: {port_text}")
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise RedisConfigurationError(f"EA_REDIS_URL 端口超出 1..65535: {port}")
    return port


def _parse_db_index(path: str) -> int:
    """从 URL 路径里解析库号（``/0`` → 0）。

    :param path: URL 的 path 部分。
    :raises RedisConfigurationError: 库号不是整数或越界。
    """
    text = path.strip("/")
    if not text:
        return 0
    try:
        index = int(text)
    except ValueError as exc:
        raise RedisConfigurationError(f"EA_REDIS_URL 的库号不是整数: {text}") from exc
    if not 0 <= index <= MAX_REDIS_DB_INDEX:
        raise RedisConfigurationError(
            f"EA_REDIS_URL 的库号超出 0..{MAX_REDIS_DB_INDEX}: {index}"
        )
    return index


def create_connection_pool(
    endpoint: RedisEndpoint, settings: Settings
) -> RedactedConnectionPool:
    """按端点与连接参数创建**惰性**连接池。

    **不会建立任何 TCP 连接** —— 真正的连接在第一次执行命令时才发生
    （Spec D3）。

    返回 :class:`RedactedConnectionPool`（脱敏 repr 的子类）——
    见该类 docstring 的理由。

    :param endpoint: 连接端点。
    :param settings: 进程配置（连接池大小与超时参数）。
    """
    connection_kwargs: dict[str, Any] = {
        "host": endpoint.host,
        "port": endpoint.port,
        "db": endpoint.db,
        "max_connections": settings.redis_max_connections,
        "socket_connect_timeout": settings.redis_socket_connect_timeout,
        "socket_timeout": settings.redis_socket_timeout,
        "health_check_interval": settings.redis_health_check_interval,
        # 显式声明，不依赖 redis-py 的版本默认值（Spec D3）。
        "decode_responses": True,
    }
    if endpoint.password is not None:
        connection_kwargs["password"] = endpoint.password
    if endpoint.tls:
        # TLS 走 redis-py 的 SSLConnection —— ``ssl=True`` 不是连接类的合法参数。
        # 客户端证书 / CA 参数属未决项（见工单索引「拆分阶段的未决项」第 1 条）。
        connection_kwargs["connection_class"] = SSLConnection
    return RedactedConnectionPool(**connection_kwargs)


def create_redis_client(settings: Settings) -> tuple[RedactedConnectionPool, Redis]:
    """创建连接池与异步客户端。

    **不会建立任何 TCP 连接**（惰性连接，Spec D3）。返回值是
    ``(连接池, 客户端)`` —— 两者都要在进程退出时被释放。

    :param settings: 进程配置。
    :raises RedisConfigurationError: 未配置 ``EA_REDIS_URL`` 或连接串非法。
    """
    raw = settings.redis_url
    if raw is None:
        raise RedisConfigurationError("未配置 EA_REDIS_URL，无法建立 Redis 客户端")

    endpoint = parse_redis_url(raw.get_secret_value())
    pool = create_connection_pool(endpoint, settings)
    # 显式传入连接池 → redis-py 不代管池的生命周期（``auto_close_connection_pool``
    # 为 False），因此释放顺序由 :class:`RedisResource` 负责：
    # 先 ``client.aclose()``，再 ``pool.disconnect()``。
    client = Redis(connection_pool=pool)
    return pool, client


def redact_redis_url(url: str) -> str:
    """返回**脱敏**后的连接串（口令以 ``***`` 代替）。

    只用于日志与诊断输出，绝不返回含明文口令的连接串
    （``CLAUDE.md`` §4 红线 11 / 14）—— 与
    :meth:`enterprise_agent.infrastructure.database.resource.DatabaseResource.redacted_url`
    同口径。

    **兜底串是本函数的契约**：任何无法安全脱敏的输入都返回
    ``<无法脱敏的连接串>``，**不抛裸异常** —— 这是「安全诊断出口」，
    调用方不该因为一个写错的端口就拿到 ``ValueError``。

    :param url: 原始连接串。
    """
    raw = url.strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        # ``urlsplit`` **本身不校验端口** —— 是**访问 ``.port`` 属性时**
        # 才抛 ``ValueError``（越界 / 非数字）。因此端口读取必须与
        # ``urlsplit`` 放在同一个 ``try`` 里，否则兜底分支拦不住它。
        port_number = parts.port
    except ValueError:
        # 连拆分 / 端口读取都失败时不回显原文 —— 原样输出可能带口令。
        return "<无法脱敏的连接串>"
    host = parts.hostname or ""
    if ":" in host:  # IPv6 字面量
        host = f"[{host}]"
    port = f":{port_number}" if port_number else ""
    path = parts.path if parts.path.startswith("/") else ""
    if parts.username or parts.password:
        return f"{parts.scheme}://:***@{host}{port}{path}"
    return f"{parts.scheme}://{host}{port}{path}"


__all__ = [
    "ALLOWED_REDIS_SCHEMES",
    "DEFAULT_REDIS_PORT",
    "MAX_REDIS_DB_INDEX",
    "RedactedConnectionPool",
    "Redis",
    "RedisConfigurationError",
    "RedisEndpoint",
    "create_connection_pool",
    "create_redis_client",
    "parse_redis_url",
    "redact_redis_url",
]
