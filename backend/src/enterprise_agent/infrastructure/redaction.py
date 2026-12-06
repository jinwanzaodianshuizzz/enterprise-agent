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

**两侧的用户名口径差异是**有意保留**的，不是分叉待修**：

* **数据库侧**保留用户名 —— SQLAlchemy 的 ``hide_password=True`` 只掩码
  口令，用户名照旧（``postgresql://acluser:***@host/db``）；
* **Redis 侧**去掉用户名 —— ACL 用户名即身份，保留它等于保留了
  「谁在访问」这条信息（``redis://:***@host``）。

两者在 Issue #55 的验收项「数据库侧与 Redis 侧**既有的脱敏输出形态不变**」
下**都不得改动**（数据库侧的既有形态还有既有用例锁定）。本契约统一的是
**掩码形态**（``***``）与**兜底行为**（安全占位符），**不是**「掩掉哪些
组成部分」—— 后者由各侧的权威能力决定。若将来要统一用户名的去留，
需另开票并同步既有用例。

**退化输入的输出形态**：旧 Redis 侧自写实现在「既无协议也无主机」时
输出 ``://``（一个不像连接串的残缺串），本契约改为输出
:data:`UNREDACTABLE` —— 与端口非法时的兜底行为一致。
**既有用例未锁定该形态**（无测试断言 ``://``），且旧形态既不携带任何
诊断信息、又不满足本模块的兜底契约。此处是**唯一**一处输出形态与
0.5D-01 不同的地方，已在 0.5F-01 票面留痕。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from types import UnionType
from typing import Annotated, Any, Union, get_args, get_origin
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


def is_secret_annotation(annotation: Any) -> bool:
    """判断一个类型注解是否为「机密类型」。

    **这是类型驱动判定的原语** —— 公开出来有两个理由：

    1. 契约的**唯一判定入口**：``is_secret_field`` / ``is_secret_path``
       都只调用它，判定规则不会在两处漂移；
    2. ``Annotated`` 形态需要**直接**判定才测得到 —— pydantic 会把
       ``model_fields[...].annotation`` 里的 ``Annotated`` 剥离掉，
       经模型字段走到的永远是「已剥离」的形态。

    机密类型 = :class:`~pydantic.SecretStr` 或其子类；
    可空形态（``SecretStr | None`` / ``Optional[SecretStr]``）同样算机密 ——
    它的非空取值就是明文。

    **``Annotated`` 形态单独处理**：``get_origin(Annotated[X, ...])`` 返回的是
    ``Annotated`` 本身而非 ``X`` —— 被注解的类型在 ``get_args()`` 的**第一位**。

    :param annotation: 类型注解。
    """
    if annotation is None:
        return False
    if isinstance(annotation, type):
        return issubclass(annotation, SecretStr)
    origin = get_origin(annotation)
    if origin is None:
        return False
    if origin is Annotated:
        # 被注解的类型是 ``get_args()`` 的第一位，其余是元数据
        args = get_args(annotation)
        return bool(args) and is_secret_annotation(args[0])
    if origin is Union or origin is UnionType:
        return any(is_secret_annotation(arg) for arg in get_args(annotation))
    if isinstance(origin, type):
        if issubclass(origin, SecretStr):
            return True
        # **容器里的机密同样算机密** —— ``list[SecretStr]`` /
        # ``dict[str, SecretStr]`` 的元素取值就是明文，只看容器本身会漏判。
        # 泛型别名的 ``origin`` 是容器类型（``list`` / ``dict`` …），
        # 其元素类型在 ``get_args()`` 里。
        return any(is_secret_annotation(arg) for arg in get_args(annotation))
    return False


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
    return is_secret_annotation(field.annotation)


def redacted_view(
    model: BaseModel,
    extra_names: Iterable[str] = (),
) -> dict[str, Any]:
    """返回模型的**保证不含明文**的可打印视图。

    * **机密字段**（按类型判定）→ :data:`REDACTED_MASK`；
      未配置（``None``）时保持 ``None`` —— 「配没配」是有效诊断信息。
    * **非机密字段** → **原样保留** —— 整份抹掉就没有诊断价值
      （端口、日志级别、白名单都要能看见）。
    * **嵌套模型** → **递归**生成同样的视图 —— 嵌套里的机密字段同样是
      明文，只处理顶层等于没处理。

    **列表与字典容器复制一份** —— 视图不该成为改动配置的旁路；容器里的
    嵌套模型同样递归处理。

    :param model: 待生成视图的模型实例。
    :param extra_names: 补充清单（字段名）。
    """
    view: dict[str, Any] = {}
    for field_name in type(model).model_fields:
        value = getattr(model, field_name, None)
        if is_secret_field(field_name, type(model), extra_names):
            view[field_name] = redact_secret(value)
        elif isinstance(value, BaseModel):
            view[field_name] = redacted_view(value, extra_names)
        elif isinstance(value, list):
            view[field_name] = [
                redacted_view(item, extra_names) if isinstance(item, BaseModel) else item
                for item in value
            ]
        elif isinstance(value, dict):
            view[field_name] = {
                key: (
                    redacted_view(item, extra_names)
                    if isinstance(item, BaseModel)
                    else item
                )
                for key, item in value.items()
            }
        else:
            view[field_name] = value
    return view


def is_secret_path(
    model: type[BaseModel],
    loc: tuple[Any, ...],
    extra_names: Iterable[str] = (),
    error_type: str = "",
) -> bool:
    """判断一条错误定位路径是否**触及机密字段**。

    **为什么不能只看路径首段**：机密字段可能位于**嵌套模型**里 ——
    错误定位形如 ``("外层模型", "内层机密字段")``。只看首段会判定为
    「非机密」，内层的明文随即随 ``input`` 泄出。

    **判定规则**（沿路径逐段下钻模型树）：

    * 路径落在**机密类型**的字段上 → **机密**；
    * 路径落在**嵌套模型**上并在那里终止 → **机密**
      —— 此时 ``input`` 是**整个嵌套模型的字典**，里面含明文
      （实测：模型级校验失败时 ``input`` 形如
      ``{"secret": "明文"}``）；
    * 其余情况 → 非机密。

    **``error_type`` 决定 ``input`` 的形态**（实测 pydantic 2.14.4）：

    ====================  =========================  ==================
    错误类型              ``loc``                    ``input``
    ====================  =========================  ==================
    ``missing``（字段缺失）  ``("内层", "普通字段")``     **整个内层字典**
    类型错误 / 值错误        ``("内层", "普通字段")``     该字段的值
    ====================  =========================  ==================

    ``missing`` 的 ``input`` 是**父级的整个值**（内层字典里含同级的
    机密字段），只看路径会判成「非机密」而把明文泄出 ——
    因此 ``missing`` 单独按**父级模型**判定。

    :param model: 路径根节点所属的模型类。
    :param loc: 错误定位路径（pydantic 的 ``loc``）。
    :param extra_names: 补充清单（字段名）。
    :param error_type: 错误类型（pydantic 的 ``type``）；留空按非
        ``missing`` 处理。
    """
    if error_type == "missing":
        # ``input`` 是**父级的整个值** —— 判定父级模型即可。
        parent = _model_at(model, loc[:-1])
        return parent is not None and _contains_secret_field(parent, extra_names)
    return _walk_loc(model, loc, extra_names, 0)


def _model_at(
    current: type[BaseModel],
    loc: tuple[Any, ...],
) -> type[BaseModel] | None:
    """定位 ``loc`` 指向的模型类（路径终点所在的模型）。

    :param current: 路径根节点所属的模型类。
    :param loc: 错误定位路径。
    """
    if not loc:
        return current
    segment = loc[0]
    rest = loc[1:]
    if not isinstance(segment, str):
        # 容器下标 —— 元素模型与上一段解析出的类型相同
        return _model_at(current, rest)
    field = current.model_fields.get(segment)
    if field is None:
        return None
    candidates = _descent(field.annotation)
    if not candidates:
        return None
    resolved = [
        _model_at(model, rest[skips:]) for model, skips in candidates
    ]
    found = [model for model in resolved if model is not None]
    if not found:
        return None
    # **分支歧义**（联合类型）—— 取**含机密字段**的那一枝：
    # 判「非机密」的风险（泄露）高于判「机密」的风险（多脱敏）。
    for model in found:
        if _contains_secret_field(model):
            return model
    return found[0]


def _walk_loc(
    current: type[BaseModel],
    loc: tuple[Any, ...],
    extra_names: Iterable[str],
    pending_skips: int,
) -> bool:
    """沿 ``loc`` 下钻模型树，判断是否触及机密字段。

    :param current: 当前所在位置的模型类。
    :param loc: 剩余的定位路径。
    :param extra_names: 补充清单（字段名）。
    :param pending_skips: 还要跳过的**容器标记段**数（容器下标 / 键）。
    """
    while pending_skips > 0 and loc:
        # 容器标记段（下标 / 键）—— 它不是模型字段名，直接跳过。
        loc = loc[1:]
        pending_skips -= 1
    if not loc:
        # 路径在这一层终止 —— ``input`` 是**这一层的值**。
        # 这一层里只要有机密字段，整个值就不能原样外泄。
        return _contains_secret_field(current, extra_names)
    segment = loc[0]
    rest = loc[1:]
    if not isinstance(segment, str):
        # 容器下标 —— 元素模型已由上一段解析出来，跳过下标继续。
        return _walk_loc(current, rest, extra_names, pending_skips)
    if segment in extra_names:
        return True
    field = current.model_fields.get(segment)
    if field is None:
        # 未声明的字段名 —— 类型驱动口径下没有对应的机密类型
        return False
    if is_secret_annotation(field.annotation):
        return True
    candidates = _descent(field.annotation)
    if not candidates:
        # 不是模型字段 —— 路径不会再落到任何模型字段上
        return False
    # **分支歧义**（联合类型）—— pydantic 的错误定位里会带上分支名
    # （``("字段", "分支A", "子字段")``），无法确定落在哪一枝。
    # 只要任一分支判为机密就保守脱敏。
    return any(
        _walk_loc(model, rest, extra_names, skips) for model, skips in candidates
    )


def _descent(annotation: Any) -> list[tuple[type[BaseModel], int]]:
    """解析字段注解，得到可下钻的**元素模型**与**待跳过的容器标记段数**。

    **穿透容器** —— ``list[Model]`` / ``dict[str, Model]`` 这类字段的元素
    同样是模型：pydantic 的错误定位会带上元素下标或键
    （``("items", 0, "子字段")`` / ``("items", "键", "子字段")``），
    必须能下钻到元素模型才判得准。

    **返回列表而非单个** —— 联合类型（``A | B``）有多个候选模型，
    调用方需要能区分「唯一候选」（可继续精确下钻）与「多候选」
    （分支歧义，只能保守处理）。

    **第二个返回值**是抵达该模型前**要跳过的容器标记段数** ——
    每穿一层容器，路径上就多一段下标 / 键。

    :param annotation: 字段注解。
    """
    if annotation is None:
        return []
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        return _descent(args[0]) if args else []
    if origin is Union or origin is UnionType:
        found: list[tuple[type[BaseModel], int]] = []
        for arg in get_args(annotation):
            found.extend(_descent(arg))
        return found
    if origin is not None:
        # 容器泛型 —— 元素类型里若含模型则下钻（多穿一层容器）
        found = []
        for arg in get_args(annotation):
            found.extend((model, skips + 1) for model, skips in _descent(arg))
        return found
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [(annotation, 0)]
    return []


def _nested_models(annotation: Any) -> list[type[BaseModel]]:
    """从字段注解里取出**全部**可下钻的模型类。

    :param annotation: 字段注解。
    """
    return [model for model, _ in _descent(annotation)]


def _contains_secret_field(
    model: type[BaseModel],
    extra_names: Iterable[str] = (),
    _seen: frozenset[type[BaseModel]] = frozenset(),
) -> bool:
    """判断模型（含其嵌套子树）里是否**存在**机密字段。"""
    if model in _seen:
        # 递归模型 —— 已在访问路径上，停止展开
        return False
    seen = _seen | {model}
    for field_name, field in model.model_fields.items():
        if field_name in extra_names:
            return True
        if is_secret_annotation(field.annotation):
            return True
        for nested in _nested_models(field.annotation):
            if _contains_secret_field(nested, extra_names, seen):
                return True
    return False


#: 文本里可能夹带的**连接串** —— 形如 ``scheme://host/...``。
#:
#: **只认形状，不认协议** —— 调用方（哪怕是 Runtime 层）不需要知道
#: 自己处理的是 AMQP 还是 HTTP。
_CONNECTION_URL_IN_TEXT = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s'\"<>]+")


def redact_connection_urls_in_text(text: str) -> str:
    """把文本里出现的**连接串**逐个换成脱敏形态。

    **为什么需要它** —— 异常消息里常夹带连接串
    （``amqp://user:口令@host:5672/vhost``），而异常文本会被写进
    数据库列、日志与运维看板。连接串带**明文口令**，直接落盘即违反
    ``CLAUDE.md`` §4 红线 11 / 14。

    **为什么放在这里而不是调用方自己写** —— 「连接串长什么样」是**协议事实**，
    不该散落在业务模块里各写一份正则（改了协议就到处要改）。

    :param text: 原始文本。
    :return: 脱敏后的文本；**非连接串部分原样保留**。
    """
    return _CONNECTION_URL_IN_TEXT.sub(
        lambda match: redact_connection_url(match.group(0)), text
    )


__all__ = [
    "CREDENTIAL_KEYS",
    "REDACTED_MASK",
    "UNREDACTABLE",
    "is_secret_annotation",
    "is_secret_field",
    "is_secret_path",
    "redact_connection_url",
    "redact_connection_urls_in_text",
    "redact_secret",
    "redacted_view",
]
