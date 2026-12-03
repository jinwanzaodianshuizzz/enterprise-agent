"""脱敏契约 —— 「可打印形态」的唯一口径（Infrastructure Layer）。

（Phase 0.5F-01 · EA-05F01-T01 · Issue #55）

**契约只有两条**：

1. **凭据一律以** :data:`REDACTED_MASK`（``***``）**代替**；
2. **无法安全脱敏时返回** :data:`UNREDACTABLE`（``<无法脱敏的连接串>``）——
   **绝不抛裸异常、绝不回显原文**。

**为什么需要这一份契约**：脱敏此前散落在四处 —— 配置校验异常路径、
Redis 连接串、数据库连接串、连接池 ``repr`` —— 机制各异、掩码形态不一。
口径一旦分叉，任何一处漏改就是一处新的明文泄露路径
（``CLAUDE.md`` §4 红线 11 / 14：凭据不落盘到明文、敏感信息不外泄）。

**为什么放在 ``infrastructure/`` 的根下而不是某个子包里**：本模块被
配置层、Redis 客户端、数据库资源三处共同使用。放进任一子包都会让另外
两处**反向依赖**该子包 —— 而配置层与 Redis 客户端之间**已经**存在
「配置层运行时引用连接层、连接层只在类型检查期引用配置层」的单向关系
（见 :mod:`enterprise_agent.infrastructure.redis.client` 的模块说明），
再叠一层反向依赖就会形成**循环导入**。放在基础设施层的根下，三处
**同层**依赖它，依赖方向保持单向。

**数据库侧保留委托**：``DatabaseResource.redacted_url()`` 继续使用
SQLAlchemy 的 ``hide_password=True``（第三方库的权威能力，其掩码形态
本就是 ``***``），本模块只负责**兜底形态**（渲染失败时返回安全占位符
而非抛异常）与**统一口径**。
"""

from __future__ import annotations

from collections.abc import Iterable
from types import UnionType
from typing import Any, Union, get_args, get_origin
from urllib.parse import urlsplit

from pydantic import BaseModel, SecretStr

#: 凭据的统一掩码形态 —— 契约第一条。
REDACTED_MASK = "***"

#: 无法安全脱敏时的安全占位符 —— 契约第二条。
#:
#: **不回显原文**：原文可能带口令，回显即等于没脱敏。
UNREDACTABLE = "<无法脱敏的连接串>"

#: 连接参数里**可能承载凭据**的键 —— 一律以 :data:`REDACTED_MASK` 占位。
#:
#: **为什么按「键集合」而不是单个字面量**：``connection_kwargs`` 是
#: redis-py 的**可扩展**字典 —— 除 ``password`` 外还有 ``username`` /
#: ``ssl_password`` / ``credential_provider`` 等凭据型参数。
#: 只按字面量 ``'password'`` 掩码，等于把「新增一个凭据参数」变成
#: 「新增一处明文泄露点」——而池的 ``repr`` 是这条防线上**唯一**的
#: 可打印形态防线。
CREDENTIAL_KEYS = frozenset({"password", "username", "ssl_password", "credential_provider"})


def redact_connection_url(url: str) -> str:
    """返回**脱敏**后的连接串（凭据以 ``***`` 代替）。

    **契约**：掩码形态为 :data:`REDACTED_MASK`；无法安全脱敏时返回
    :data:`UNREDACTABLE`，**不抛裸异常、不回显原文**。

    脱敏出口用于日志与诊断 —— 调用方不该因为一个写错的端口就拿到
    ``ValueError``，更不该拿到含明文口令的原文。

    **保留的诊断信息**：协议、主机、端口、路径 —— 脱敏只动凭据，
    剩下的信息才是排障要用的。**query 与参数段一律丢弃** ——
    query 里可能夹带凭据（``?password=...``），且本工程的连接参数
    一律用独立配置项表达（ADR-0024 D2）。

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
        return UNREDACTABLE
    if not parts.scheme and not parts.netloc:
        # 既没有协议也没有主机 —— 不是连接串，无从「脱敏」：
        # 回显原文（哪怕它长得像口令）比输出一个假连接串更危险。
        return UNREDACTABLE
    host = parts.hostname or ""
    if ":" in host:  # IPv6 字面量
        host = f"[{host}]"
    port = f":{port_number}" if port_number else ""
    path = parts.path if parts.path.startswith("/") else ""
    if parts.username or parts.password:
        # **用户名与口令一并去掉** —— 用户名同样是凭据（ACL 用户名
        # 即身份），保留它等于保留了「谁在访问」这条信息。
        return f"{parts.scheme}://:{REDACTED_MASK}@{host}{port}{path}"
    return f"{parts.scheme}://{host}{port}{path}"


def redact_secret(value: Any) -> str | None:
    """把机密值统一成掩码；未配置（``None``）时保持 ``None``。

    **未配置与已配置但已脱敏是两回事** —— 抹成同一个形态会丢掉
    「这项到底配没配」这条诊断信息。

    :param value: 机密值；``None`` 表示未配置。
    """
    if value is None:
        return None
    return REDACTED_MASK


def is_secret_field(
    name: str,
    model: type[BaseModel],
    extra_names: Iterable[str] = (),
) -> bool:
    """判断模型的某个字段是否**按机密承载**。

    **类型驱动** —— 字段类型是机密类型即自动受保护，**无需任何登记**：
    新增机密字段忘记登记，从「必然明文泄露」降为「不可能」
    （规格 D6 / ADR-0022 D5：连接串整体按机密承载）。

    ``extra_names`` 是**补充清单** —— 仅供「类型不是机密、但内容仍需
    脱敏」的字段登记使用（如需整体脱敏的复合值），当前为空。

    :param name: 字段名。
    :param model: 字段所属的模型类。
    :param extra_names: 补充清单（字段名）。
    """
    if name in extra_names:
        return True
    field = model.model_fields.get(name)
    if field is None:
        return False
    return _is_secret_annotation(field.annotation)


def _is_secret_annotation(annotation: Any) -> bool:
    """判断一个类型注解是否为「机密类型」。

    机密类型 = :class:`~pydantic.SecretStr` 或其子类；
    可空形态（``SecretStr | None`` / ``Optional[SecretStr]``）同样算机密 ——
    它的非空取值就是明文。
    """
    if annotation is None:
        return False
    if isinstance(annotation, type):
        return issubclass(annotation, SecretStr)
    origin = get_origin(annotation)
    if origin is None:
        return False
    if origin is Union or origin is UnionType:
        return any(_is_secret_annotation(arg) for arg in get_args(annotation))
    if isinstance(origin, type):
        # ``Annotated[SecretStr, ...]`` 的 origin 即被注解的类型
        return issubclass(origin, SecretStr)
    return False


__all__ = [
    "CREDENTIAL_KEYS",
    "REDACTED_MASK",
    "UNREDACTABLE",
    "is_secret_field",
    "redact_connection_url",
    "redact_secret",
]
