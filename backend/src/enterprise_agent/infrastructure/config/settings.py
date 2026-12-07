"""进程级配置入口（``Settings``）。

（Phase 0.5F-01 · EA-05F01-T02 / EA-05F01-T03 · Issue #56 / #57）

**定位**：进程启动参数（环境、端口、日志、CORS 白名单等），来源是**环境变量**，
前缀 ``EA_*``。五个 Worker 进程与 API 进程共用同一份读取路径。

**与 Agent 运行时配置严格分离**（ADR-0020 D4）：

* 本模块的 ``Settings`` —— 进程级，来自环境变量；
* ``app.agent_config`` / ``app.config_snapshot`` 等表 —— Agent 运行时配置，
  事实来源是 PostgreSQL，由 Config Snapshot 固化。

两者不是同一套东西，禁止混用命名或互相替代（``CLAUDE.md`` §5.4）。

**为什么放在 ``infrastructure/`` 而不是 ``application/``**：Worker 进程也要读这份配置，
放进 Application Layer 会让 Worker 反向依赖上层，违反 ``CLAUDE.md`` §3 的依赖方向
（ADR-0020 D3）。

**环境矩阵**（规格 D5）—— "各环境有何不同"只有**这一张表**，不再散落在代码里：

======================  ====================  ====================  ====================
维度                    development          testing               production
======================  ====================  ====================  ====================
OpenAPI 文档            默认开启（可显式关闭）  默认开启              **默认关闭；显式开启
                                                                一律拒绝**（护栏二）
JSON 结构化日志         默认关闭（可显式开启）  默认关闭              默认开启（可显式关闭）
错误响应含内部细节      是                    是                    **恒否**（不可配置）
``EA_DATABASE_URL``     可空（未启用数据库）   可空                  **必填**
``EA_REDIS_URL``        可空（未启用 Redis）   可空                  可空（**不强制** ——
                                                                非事实来源）
数据库 / Redis 连接目标  任意                  **仅限本机**（护栏一）  任意
CORS 通配来源 + 携带凭据 允许                  允许                  **拒绝**
======================  ====================  ====================  ====================

**两条启动期护栏**（规格 D5）—— 均为**拒绝启动**，不是运行期告警：

* **护栏一**：``testing`` 环境的连接目标（``EA_DATABASE_URL`` /
  ``EA_REDIS_URL`` 的 host）必须落在本机集合；确需连别处时，
  显式设置 ``EA_ALLOW_REMOTE_HOSTS=<host1,host2>`` 放行
  —— 与测试侧 ``EA_TEST_ALLOW_NONLOCAL_ADMIN`` 同构：**默认禁止，例外需显式声明**；
* **护栏二**：``production`` 环境**拒绝显式开启** OpenAPI 文档
  —— 默认关闭只是"恰好"挡住，显式环境变量能把它打开，而生产接口文档属信息暴露。

**Phase 1.0 新增护栏**（ADR-0026 D6）：``production`` 环境**禁止配置开发态身份**
（``EA_DEV_IDENTITY_TENANT_ID`` / ``EA_DEV_IDENTITY_USER_ID`` /
``EA_DEV_IDENTITY_ROLES``）—— 开发态身份是**写死**的租户与用户，
生产环境配了它就等于以同一个固定身份对外服务。**拒绝启动**，无例外。

**校验与聚合**（规格 D8）—— 构造期失败即拒绝启动，且**一次报出全部问题**：
字段级错误与模型级错误**共存不互吞**（见 :func:`_aggregate_validation_error`）。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, Literal, cast
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_core import InitErrorDetails, PydanticCustomError
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from enterprise_agent.infrastructure.rabbitmq.client import parse_rabbitmq_url
from enterprise_agent.infrastructure.redaction import (
    REDACTED_MASK,
    is_secret_path,
    redacted_view,
)
from enterprise_agent.infrastructure.redis.client import parse_redis_url

#: 默认允许的前端来源 —— 开发环境前端地址（Vue dev server）。
DEFAULT_CORS_ORIGINS: list[str] = ["http://localhost:5173"]

#: ``EA_DATABASE_URL`` 允许的方言前缀。
#: ``postgres://`` 是历史写法，一并接受（规范化在
#: :mod:`enterprise_agent.infrastructure.database.engine` 中完成）。
ALLOWED_DATABASE_DIALECTS = frozenset({"postgresql", "postgres", "postgresql+psycopg"})

#: **本机地址集合** —— ``testing`` 环境的连接目标护栏（规格 D5 护栏一）。
#:
#: 与测试侧的 :data:`tests.settings.LOCAL_HOSTS` 同口径：``127.0.0.1`` /
#: ``localhost`` / ``::1`` 三种写法都算本机。
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

#: **补充清单** —— 「类型不是机密、但内容仍需脱敏」的字段登记处（当前为空）。
#:
#: 机密字段的判定**以类型为准**（:func:`is_secret_field`）：字段类型是
#: 机密类型即自动受保护，**无需任何登记**。本清单只承担剩下的那部分场景
#: —— 类型看着不机密、内容却仍是敏感值（例如需整体脱敏的复合值）。
#:
#: **为什么保留一个空清单**：将来出现此类字段时有处可登记，
#: 且不必为此改动机密判定机制。
#:
#: pydantic 的 ``hide_input_in_errors=True`` **只影响 ``str(异常)``**；
#: ``ValidationError.errors()`` / ``.json()`` 仍带原始 ``input``，
#: 而这两者才是异常处理器实际记录与序列化用的形态。
#: 因此在 :meth:`Settings._validate_and_aggregate` 里统一改写。
SUPPLEMENTARY_SECRET_FIELDS: frozenset[str] = frozenset()


def _with_env_var_name(msg: str, loc: tuple[Any, ...], model: type[BaseSettings]) -> str:
    """给**顶层字段**的错误消息补上环境变量名。

    **为什么**：规格 D8 要求错误消息「点名是哪个变量」—— pydantic 原生的
    字段级错误只给出**字段名**（``port``），运维看到的是「哪个配置项配错了」，
    而不是「该设哪个环境变量」。补上 ``EA_PORT`` 后，错误消息可直接照抄到
    环境变量上排查。

    **只补顶层字段** —— 嵌套模型里的字段没有对应的环境变量，
    补了反而误导。
    """
    if len(loc) != 1 or not isinstance(loc[0], str):
        return msg
    if loc[0] not in model.model_fields:
        return msg
    # **前缀取自模型自身** —— 变量名规则（``env_prefix`` + 字段名大写）只
    # 在模型配置里声明一处，此处不另写一份字面量。
    prefix = model.model_config.get("env_prefix") or ""
    var_name = f"{prefix}{loc[0].upper()}"
    if var_name in msg:
        return msg
    return f"{msg}（环境变量 {var_name}）"


def _redacted_details(
    exc: ValidationError,
    model: type[BaseSettings],
) -> list[InitErrorDetails]:
    """把校验错误里的**机密输入值**换成占位符，返回可重建的明细。

    **为什么需要它**：pydantic 的 ``hide_input_in_errors=True`` 只让
    ``str(exc)`` 不回显 ``input_value``；但 ``exc.errors()`` 与
    ``exc.json()`` 仍带**明文连接串**（含口令）—— 而异常处理器与日志
    记录的恰恰是这两个形态。实测：连接串校验失败时，
    ``exc.errors()[0]["input"]`` 是完整的 ``redis://:明文口令@host/db``。

    **改写方式**：用 ``ValidationError.from_exception_data`` 重建一份错误。

    * **机密字段**（按**类型**判定，见 :func:`is_secret_field`）与
      **模型级错误**（``loc`` 为空，``input`` 是整份输入字典）：
      ``input`` 换成 :data:`~enterprise_agent.infrastructure.redaction.REDACTED_MASK`，
      ``ctx`` 一并丢弃（``ctx`` 里可能夹带原始值）。
    * **其余字段**：``type`` / ``loc`` / ``msg`` / ``ctx`` **原样保留** ——
      例如 ``greater_than_equal`` 的阈值 ``ctx``（``{"ge": 1}``）是有效的
      诊断信息，不该因为脱敏而丢失。

    :param exc: 原始校验错误。
    :param model: 字段所属的模型类（用于类型驱动的机密判定）。
    """
    details: list[InitErrorDetails] = []
    for err in exc.errors():
        loc = tuple(err.get("loc", ()))
        # **按路径判定**，不只看首段 —— 机密字段可能位于嵌套模型里
        # （见 :func:`is_secret_path`）。模型级错误（``loc`` 为空）的
        # ``input`` 是整份输入，同样按机密处理。
        #
        # **错误类型必须一并传入** —— ``missing``（字段缺失）的 ``input``
        # 是**父级的整个值**（含同级的机密字段明文），判定口径与其他
        # 错误类型不同（见 :func:`is_secret_path` 的说明）。
        is_secret = not loc or is_secret_path(
            model, loc, SUPPLEMENTARY_SECRET_FIELDS, err["type"]
        )
        if is_secret:
            details.append(
                InitErrorDetails(
                    type=PydanticCustomError(
                        err["type"], _with_env_var_name(err["msg"], loc, model)
                    ),
                    loc=loc,
                    input=REDACTED_MASK,
                )
            )
        else:
            # **保留 ctx** —— 例如 ``greater_than_equal`` 的阈值
            # （``{"ge": 1}``）是有效的诊断信息，不该因为脱敏而丢失。
            details.append(
                InitErrorDetails(
                    type=PydanticCustomError(
                        err["type"],
                        _with_env_var_name(err["msg"], loc, model),
                        err.get("ctx") or {},
                    ),
                    loc=loc,
                    input=err.get("input"),
                )
            )
    return details


def sanitize_validation_error(
    exc: ValidationError,
    model: type[BaseSettings] | None = None,
) -> ValidationError:
    """把校验错误里的**机密输入值**换成占位符。

    **为什么需要它**：pydantic 的 ``hide_input_in_errors=True`` 只让
    ``str(exc)`` 不回显 ``input_value``；但 ``exc.errors()`` 与
    ``exc.json()`` 仍带**明文连接串**（含口令）—— 而异常处理器与日志
    记录的恰恰是这两个形态。

    :param exc: 原始校验错误。
    :param model: 字段所属的模型类（用于类型驱动的机密判定）；
        ``None`` 时按本模块的 :class:`Settings` 处理。
    :return: 输入值已脱敏的等价错误。
    """
    target_model = model if model is not None else Settings
    return ValidationError.from_exception_data(exc.title, _redacted_details(exc, target_model))


# --------------------------------------------------------------------------------------
# 模型级规则 —— 「跨字段」的约束，集中在一处求值（规格 D8）
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _FieldView:
    """模型级规则求值用的**字段视图**。

    **两种形态**：

    * **已校验视图** —— 字段值是 pydantic 校验后的类型（``bool`` / 枚举 / 列表）；
    * **原始视图** —— 字段值是「构造参数 / 环境变量」的原始形态（多为字符串），
      缺省字段回落到**字段默认值**。

    规则对两种形态用**同一套取值辅助函数**，因此不必写两份规则 ——
    字段级错误发生时，模型级规则仍能在**原始值**上求值（这正是
    「字段级错误与模型级错误共存」的前提）。
    """

    value_getter: Callable[[str], Any]
    errored_fields: frozenset[str]

    def get(self, name: str) -> Any:
        """取字段值。"""
        return self.value_getter(name)

    def has_error(self, name: str) -> bool:
        """该字段是否**已有字段级错误**（已有则不再重复报规则错误）。"""
        return name in self.errored_fields


def _get_environment(view: _FieldView) -> Environment | None:
    """取运行环境 —— 无法判定时返回 ``None``（不据此触发任何规则）。"""
    value = view.get("environment")
    if isinstance(value, Environment):
        return value
    if isinstance(value, str):
        try:
            return Environment(value.strip().lower())
        except ValueError:
            return None
    return None


def _get_bool(view: _FieldView, name: str) -> bool | None:
    """取布尔值 —— 兼容**已校验的** ``bool`` 与**原始的**字符串。"""
    value = view.get(name)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "t", "yes", "y", "on"}:
            return True
        if text in {"0", "false", "f", "no", "n", "off"}:
            return False
    return None


def _parse_list_text(text: str, *, label: str) -> list[str]:
    """把「逗号分隔或 JSON 数组」的文本解析成字符串列表。

    **两种写法都支持** —— 运维最自然的是逗号分隔，JSON 数组也接受。

    :param text: 已去空白、且**非空**的文本。
    :param label: 出错时用于点名的配置项（写进错误消息）。
    :return: 解析结果。
    :raises ValueError: 文本是 JSON 但**非法**或**不是数组**。
    """
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{label} 不是合法的 JSON 数组: {exc}") from exc
        if not isinstance(parsed, list):
            raise ValueError(f"{label} 必须是列表")
        return [str(item).strip() for item in parsed if str(item).strip()]
    return [item.strip() for item in text.split(",") if item.strip()]


def _get_str_list(view: _FieldView, name: str) -> list[str]:
    """取字符串列表 —— 兼容**已校验的**列表与**原始的**逗号分隔 / JSON 串。

    **宽松口径**：解析不了就当作「空列表」，**不抛异常** ——
    这里是模型级规则的取值辅助，字段级错误另有校验器负责报错。
    """
    value = view.get(name)
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            return _parse_list_text(text, label=name)
        except ValueError:
            return []
    return []


def _get_connection_string(view: _FieldView, name: str) -> str:
    """取连接串原文 —— 兼容**已校验的** ``SecretStr`` 与**原始的**字符串。"""
    value = view.get(name)
    if value is None:
        return ""
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, str):
        return value
    return ""


def _rule_production_requires_database(view: _FieldView) -> str | None:
    """生产环境必须配置数据库连接串（ADR-0022 D2）。"""
    if _get_environment(view) is not Environment.PRODUCTION:
        return None
    if view.has_error("database_url"):
        return None
    if _get_connection_string(view, "database_url").strip():
        return None
    return "生产环境必须配置 EA_DATABASE_URL（ADR-0022 D2）"


def _rule_production_forbids_wildcard_cors(view: _FieldView) -> str | None:
    """生产环境禁止「CORS 通配来源 + 携带凭据」组合（ADR-0020 D7）。"""
    if _get_environment(view) is not Environment.PRODUCTION:
        return None
    if view.has_error("cors_origins") or view.has_error("cors_allow_credentials"):
        return None
    if "*" not in _get_str_list(view, "cors_origins"):
        return None
    if _get_bool(view, "cors_allow_credentials") is not True:
        return None
    return (
        "生产环境禁止 CORS 通配来源与携带凭据同时开启"
        "（EA_CORS_ORIGINS=* 与 EA_CORS_ALLOW_CREDENTIALS=true）（ADR-0020 D7）"
    )


def _rule_production_forbids_openapi(view: _FieldView) -> str | None:
    """生产环境拒绝**显式**开启 OpenAPI 文档（规格 D5 护栏二）。

    默认关闭只是「恰好」挡住 —— 显式环境变量能把它打开，
    而生产接口文档属信息暴露，应由配置**拒绝**。
    """
    if _get_environment(view) is not Environment.PRODUCTION:
        return None
    if view.has_error("enable_openapi_docs"):
        return None
    if _get_bool(view, "enable_openapi_docs") is not True:
        return None
    return "生产环境禁止显式开启 OpenAPI 文档（EA_ENABLE_OPENAPI_DOCS=true）（规格 D5 护栏二）"


def _rule_testing_local_only(view: _FieldView) -> str | None:
    """testing 环境的连接目标必须是本机（规格 D5 护栏一）。

    **默认禁止，例外需显式声明** —— 逃逸开关是 ``EA_ALLOW_REMOTE_HOSTS``
    （逗号分隔的主机清单），与测试侧 ``EA_TEST_ALLOW_NONLOCAL_ADMIN`` 同构。
    """
    if _get_environment(view) is not Environment.TESTING:
        return None
    allowed = {host.strip().lower() for host in _get_str_list(view, "allow_remote_hosts")}
    for var_name, field_name in (
        ("EA_DATABASE_URL", "database_url"),
        ("EA_REDIS_URL", "redis_url"),
        ("EA_RABBITMQ_URL", "rabbitmq_url"),
    ):
        if view.has_error(field_name):
            continue
        text = _get_connection_string(view, field_name).strip()
        if not text:
            continue
        try:
            host = urlsplit(text).hostname
        except ValueError:
            continue
        if not host:
            continue
        normalized = host.strip().lower()
        if normalized in LOCAL_HOSTS or normalized in allowed:
            continue
        return (
            f"testing 环境禁止连接非本机地址（{var_name} 指向 {host}）；"
            "如确需连接，请显式设置 EA_ALLOW_REMOTE_HOSTS 列出该主机"
            "（规格 D5 护栏一）"
        )
    return None


def _rule_production_forbids_dev_identity(view: _FieldView) -> str | None:
    """生产环境**禁止**配置开发态身份（Phase 1.0 · ADR-0026 D6）。

    **为什么是拒绝启动而不是运行期告警**：开发态身份是**写死的**租户与
    用户 —— 生产环境一旦配了它，所有请求都会以同一个固定身份对外服务，
    且不会有任何提示。与既有 production 护栏（必须配 ``EA_DATABASE_URL``、
    禁 CORS 通配 + 凭据、禁显式开 OpenAPI）同构：**默认拒绝，例外不存在**。

    正式 IAM 登录接入后（本阶段的下一个切片）这个护栏自然不再需要 ——
    那时身份来自令牌，而不是来自环境变量。
    """
    if _get_environment(view) is not Environment.PRODUCTION:
        return None
    for var_name, field_name in (
        ("EA_DEV_IDENTITY_TENANT_ID", "dev_identity_tenant_id"),
        ("EA_DEV_IDENTITY_USER_ID", "dev_identity_user_id"),
        ("EA_DEV_IDENTITY_ROLES", "dev_identity_roles"),
    ):
        if view.has_error(field_name):
            continue
        value = view.get(field_name)
        if isinstance(value, str):
            configured = bool(value.strip())
        elif isinstance(value, (list, tuple)):
            configured = bool([item for item in value if str(item).strip()])
        else:
            configured = False
        if configured:
            return (
                f"生产环境禁止配置开发态身份（{var_name}）"
                "（Phase 1.0 · ADR-0026 D6）"
            )
    return None


def _rule_production_requires_token_secret(view: _FieldView) -> str | None:
    """生产环境**必须**配置令牌签名密钥，且长度 ≥ 32（Phase 1.1 · ADR-0037 D5）。

    **为什么是拒绝启动而不是运行期告警**：生产环境没有令牌密钥就没有
    身份来源 —— 每个请求都会 401，而根因只是「少配一个环境变量」。
    与既有 production 护栏同构：**默认拒绝，例外需显式声明**。

    **为什么有长度下限** —— HS256 的密钥强度取决于**密钥长度**；
    32 字符是基本的熵门槛。太短的密钥让令牌可被离线穷举伪造。

    :param view: 字段视图。
    :return: 违规消息；合规时返回 ``None``。
    """
    if _get_environment(view) is not Environment.PRODUCTION:
        return None
    if view.has_error("auth_token_secret"):
        return None
    value = view.get("auth_token_secret")
    if value is None:
        return (
            "生产环境必须配置 EA_AUTH_TOKEN_SECRET"
            "（Phase 1.1 · ADR-0037 D5）"
        )
    secret_text = value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)
    if not secret_text.strip():
        return (
            "生产环境必须配置 EA_AUTH_TOKEN_SECRET"
            "（Phase 1.1 · ADR-0037 D5）"
        )
    if len(secret_text) < 32:
        return (
            f"EA_AUTH_TOKEN_SECRET 长度不得少于 32 字符（当前 {len(secret_text)}）"
            "（Phase 1.1 · ADR-0037 D5）"
        )
    return None


def _rule_checkpointer_pool_max_not_below_min(view: _FieldView) -> str | None:
    """Checkpointer 连接池的**最大连接数不得小于最小连接数**。

    **为什么是拒绝启动而不是运行期告警** —— 上限小于下限的池建不起来
    （``psycopg_pool`` 直接抛错），而那个抛错发生在**Worker 启动期**，
    报错现场离「配置写反了」很远。构造期就拦下，排障成本最低。

    :param view: 字段视图。
    :return: 违规消息；合规时返回 ``None``。
    """
    if view.has_error("checkpointer_pool_min_size") or view.has_error(
        "checkpointer_pool_max_size"
    ):
        return None
    min_size = view.get("checkpointer_pool_min_size")
    max_size = view.get("checkpointer_pool_max_size")
    if isinstance(min_size, int) and isinstance(max_size, int) and max_size < min_size:
        return (
            f"EA_CHECKPOINTER_POOL_MAX_SIZE（{max_size}）不得小于 "
            f"EA_CHECKPOINTER_POOL_MIN_SIZE（{min_size}）"
        )
    return None


#: 全部模型级规则 —— **一处**求值，顺序即报告顺序。
MODEL_LEVEL_RULES: tuple[Callable[[_FieldView], str | None], ...] = (
    _rule_production_requires_database,
    _rule_production_forbids_wildcard_cors,
    _rule_production_forbids_openapi,
    _rule_testing_local_only,
    _rule_production_forbids_dev_identity,
    _rule_production_requires_token_secret,
    _rule_checkpointer_pool_max_not_below_min,
)


def _collect_rule_errors(view: _FieldView) -> list[str]:
    """求全部模型级规则，返回**全部**违规消息。"""
    errors: list[str] = []
    for rule in MODEL_LEVEL_RULES:
        message = rule(view)
        if message:
            errors.append(message)
    return errors


def _instance_view(model: type[BaseSettings], instance: Any) -> _FieldView:
    """构造**已校验**视图 —— 字段值是校验后的类型。"""

    def getter(name: str) -> Any:
        return getattr(instance, name, None)

    return _FieldView(getter, frozenset())


def _raw_view(
    model: type[BaseSettings],
    raw_data: Any,
    errored_fields: frozenset[str],
) -> _FieldView:
    """构造**原始**视图 —— 字段值是构造参数 / 环境变量的原始形态。

    **缺省字段回落字段默认值** —— 否则「未设置」与「设置为默认值」
    会被混为一谈（例如 ``EA_CORS_ALLOW_CREDENTIALS`` 未设置时默认值为
    ``True``，不回落默认值就会漏判「通配来源 + 凭据」这条规则）。
    """
    data: Mapping[str, Any] = raw_data if isinstance(raw_data, Mapping) else {}

    def getter(name: str) -> Any:
        if name in data:
            return data[name]
        field = model.model_fields.get(name)
        if field is None:
            return None
        return field.get_default(call_default_factory=True)

    return _FieldView(getter, errored_fields)


def _errored_fields(exc: ValidationError) -> frozenset[str]:
    """取**已有字段级错误**的顶层字段名集合。"""
    fields: set[str] = set()
    for err in exc.errors():
        loc = err.get("loc") or ()
        if loc and isinstance(loc[0], str):
            fields.add(loc[0])
    return frozenset(fields)


def _rule_details(errors: Sequence[str]) -> list[InitErrorDetails]:
    """把模型级错误消息转成可重建的明细。

    ``loc`` 为空 —— 与 pydantic 原生的模型级错误形态一致；
    ``input`` 一律换成掩码（模型级错误的 ``input`` 是**整份输入**，
    含同级机密字段明文）。
    """
    return [
        InitErrorDetails(
            type=PydanticCustomError("value_error", message),
            loc=(),
            input=REDACTED_MASK,
        )
        for message in errors
    ]


def _aggregate_validation_error(
    exc: ValidationError,
    model: type[BaseSettings],
    raw_data: Any,
) -> ValidationError:
    """把**字段级错误**与**模型级错误**聚合成**一份**异常。

    **为什么要聚合**：pydantic 的模型级校验器只在字段全部合法后才运行 ——
    字段一旦出错，模型级规则**根本没被执行**，运维改一个启一次、反复试错。
    本函数在字段级错误存在时**仍按原始值求值模型级规则**，把两类错误
    **一次性**报出。

    **为什么模型级错误可以按原始值求值**：规则只依赖
    「环境 / 连接串 / 开关」这几个字段，而它们的原始值（环境变量字符串）
    与校验后的值语义一致；某个字段若已有字段级错误，则**跳过**依赖它的规则
    （避免「既说格式非法、又说没配」这种自相矛盾的两条错误）。
    """
    field_details = _redacted_details(exc, model)
    view = _raw_view(model, raw_data, _errored_fields(exc))
    rule_errors = _collect_rule_errors(view)
    return ValidationError.from_exception_data(
        exc.title, [*field_details, *_rule_details(rule_errors)]
    )


class Environment(StrEnum):
    """运行环境。

    三种环境的差异集中在少量开关上（OpenAPI 文档、日志格式、CORS 策略、
    错误细节暴露），由 :class:`Settings` 的派生属性统一裁决，
    避免业务代码里到处写 ``if env == "production"``。
    """

    DEVELOPMENT = "development"
    TESTING = "testing"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """应用进程配置。

    **加载规则**：

    * 只读环境变量，前缀 ``EA_``（例如 ``EA_LOG_LEVEL=DEBUG``）；
    * **不加载 ``.env`` 文件**（ADR-0020 D6）—— 只用环境变量，
      由 Docker Compose / shell 注入；``backend/.env.example`` 是模板，
      真实文件不入库；
    * 构造参数优先级高于环境变量 —— 测试可以显式构造一份确定性配置。
    """

    model_config = SettingsConfigDict(
        env_prefix="EA_",
        env_file=None,  # 明确关闭 .env 加载（ADR-0020 D6）
        env_file_encoding=None,
        extra="ignore",
        case_sensitive=False,
        # **空字符串环境变量一律视为「未设置」**。
        # 运维常写 `EA_LOG_JSON=` / `EA_PORT=` 表示「不指定，交给默认值」；
        # 若不忽略空串，pydantic 的 bool / int 解析会直接抛 ValidationError，
        # 进程在启动阶段就起不来（`.env.example` 对这两个开关的说明即为此义）。
        env_ignore_empty=True,
        # **校验失败时不回显输入值** —— 连接串（数据库 / Redis）整体按机密承载，
        # pydantic 默认会把 ``input_value`` 写进 ``ValidationError`` 的文本，
        # 那会让**明文口令**随异常栈进入日志（``CLAUDE.md`` §4 红线 11 / 14）。
        # 隐藏输入值后，错误文本里只剩字段名与本模块给出的说明。
        hide_input_in_errors=True,
    )

    # —— 运行环境 ——
    environment: Environment = Environment.DEVELOPMENT

    # —— 环境隔离（护栏开关）——
    #: **testing 环境连接目标的放行主机清单**（规格 D5 护栏一）。
    #:
    #: testing 环境默认**禁止**连接非本机地址；确需连接时，在这里显式列出
    #: 主机名（逗号分隔）。**默认禁止，例外需显式声明** ——
    #: 与测试侧 ``EA_TEST_ALLOW_NONLOCAL_ADMIN`` 同构。
    #:
    #: 留空 = 未设置 = 不放行任何主机。CI 容器网络里的服务名即靠此开关放行。
    allow_remote_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # —— 应用标识 ——
    app_name: str = "enterprise-agent"
    app_version: str = "0.1.0"

    # —— 服务监听 ——
    host: str = "0.0.0.0"  # 容器内需监听全部网卡，由编排层暴露端口
    port: int = 8000

    # —— 路由前缀 ——
    #: 业务 API 版本前缀（ADR-0020 D1）。
    api_prefix: str = "/api/v1"
    #: 健康探针前缀（不在版本前缀之下 —— 探针不应随业务版本变动而失效）。
    health_prefix: str = "/health"

    # —— 日志 ——
    log_level: str = "INFO"
    #: JSON 结构化日志；``None`` 表示由环境自动决定（生产用 JSON，其余用文本）。
    log_json: bool | None = None

    # —— CORS ——
    #: 允许的前端来源白名单。支持逗号分隔或 JSON 数组两种写法。
    #: 留空（空串环境变量）视为「未设置」，回落到 :data:`DEFAULT_CORS_ORIGINS`。
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_CORS_ORIGINS)
    )
    cors_allow_credentials: bool = True

    # —— OpenAPI 文档 ——
    #: ``None`` 表示由环境自动决定（生产关闭，其余开启）。
    enable_openapi_docs: bool | None = None

    # —— 请求上下文 ——
    #: 客户端可传入的请求 ID 头（用于跨系统串联日志）。
    request_id_header: str = "X-Request-ID"
    #: 是否接受客户端传入的请求 ID（仅接受合规字符，长度受限）。
    accept_incoming_request_id: bool = True
    max_request_id_length: int = 64

    # —— 数据库（PostgreSQL）——
    #: 连接串（含口令）。**整体按机密处理** —— 用 ``SecretStr`` 承载，
    #: 日志、异常栈、配置序列化里只会出现掩码，不会出现明文口令
    #: （``CLAUDE.md`` §4 红线 11）。
    #: 留空 = 未配置数据库（开发 / 单元测试环境无需数据库即可启动）。
    database_url: SecretStr | None = None
    #: 连接池常驻连接数。
    database_pool_size: int = 5
    #: 连接池溢出连接数（常驻连接打满后临时新建的上限）。
    database_max_overflow: int = 10
    #: 等待可用连接的最长秒数（超时抛 ``TimeoutError``）。
    database_pool_timeout: float = 30.0
    #: 连接最大存活秒数（超过则回收重建，避免命中服务端超时断开）。
    database_pool_recycle: int = 1800
    #: 建立 TCP 连接的最长秒数（连接串里的口令错误等场景不会无限期挂起）。
    database_connect_timeout: int = 10

    # —— Redis ——
    #: 连接串（含口令）。**整体按机密处理** —— 与数据库连接串同口径：
    #: 日志、异常栈、配置序列化里只会出现掩码（``CLAUDE.md`` §4 红线 11）。
    #: 留空 = **未启用** Redis。
    #:
    #: **生产环境不强制配置** —— Redis 在基线 §13.4 中的定位是
    #: 「缓存 / Pub/Sub / 限流 / 协调」，**不是事实来源**；
    #: 强制必填只会制造「为了启动而配置一个用不上的依赖」的假仪式。
    #: 缺失时的行为是「资源保持未启用」，与数据库的「生产必填」形成**有意的差别**。
    redis_url: SecretStr | None = None
    #: Redis 连接池最大连接数。
    redis_max_connections: int = Field(default=10, ge=1)
    #: 建立 TCP 连接的最长秒数。
    redis_socket_connect_timeout: float = Field(default=5.0, gt=0)
    #: 单次命令的 socket 读写超时秒数。
    redis_socket_timeout: float = Field(default=5.0, gt=0)
    #: 连接空闲多久后发送一次健康检查（秒）；``0`` 表示关闭。
    redis_health_check_interval: int = Field(default=30, ge=0)

    # —— RabbitMQ（Phase 2.0b 切片 B · ADR-0034 D4）——
    #
    #: 连接串（含口令）。**整体按机密处理** —— 与数据库 / Redis 连接串
    #: 同口径：日志、异常栈、配置序列化里只会出现掩码
    #: （``CLAUDE.md`` §4 红线 11）。
    #: 留空 = **未启用** RabbitMQ（API 进程不需要它）。
    #:
    #: **Worker 进程必须配置** —— 未配置时 Worker 拒绝启动
    #: （生产化必须显式配置，不能靠默认值蒙混；与 ``EA_DATABASE_URL``
    #: 在 production 的护栏同一口径）。该检查属 Worker 装配层（T08）。
    rabbitmq_url: SecretStr | None = None
    #: 事件交换机名（topic，durable）。
    rabbitmq_exchange: str = "ea.events"
    #: Agent Worker 的消费队列名（durable）。
    rabbitmq_queue: str = "ea.agent.tasks"
    #: 死信交换机名 —— 消费端 NACK(requeue=False) 的去处。
    rabbitmq_dead_letter_exchange: str = "ea.events.dlx"
    #: 死信队列名。
    rabbitmq_dead_letter_queue: str = "ea.agent.tasks.dlq"
    #: 每消费者的预取数 —— **公平分发**的关键。
    rabbitmq_prefetch: int = Field(default=1, ge=1)
    #: 单次发布（含建连）的超时秒数。
    rabbitmq_publish_timeout_seconds: float = Field(default=10.0, gt=0)
    #: AMQP 心跳间隔（秒）；``0`` 表示关闭心跳。
    rabbitmq_heartbeat_seconds: int = Field(default=30, ge=0)

    # —— Worker 运行参数（Phase 2.0b 切片 B · 规格 §12）——
    #
    #: **这五项是 Worker 进程自己的参数** —— API 进程不消费它们，
    #: 因此**默认值对 API 无意义**，对 Worker 有意义。
    #: 唯一入口仍在配置层：Worker 装配时从**这一份**配置读值，
    #: 不另从环境变量取第二套（否则会出现「两个口径」）。
    #:
    #: Worker 池类型 —— ``agent`` / ``tool`` / ``rag`` / ``maintenance``。
    #:
    #: **取值在配置层就收窄** —— 拼错的值若放任过关，要到**登记 Worker 行**
    #: 时才被 DDL 的 CHECK 约束拒绝（那时进程已经起来了、还可能已经消费了
    #: 别的消息）。配置错误的正确暴露时机是**启动期**。
    #:
    #: **取值来源**：DDL 的 ``worker_pool_type_check`` 约束与
    #: ``runtime.worker.models.WorkerPoolType``（本层**不能**反向依赖
    #: Runtime 层，故此处按规格 §12 的字面取值列出 —— 同一组字面量的
    #: 三处副本，**改一处就要改三处**）。
    worker_pool_type: Literal["agent", "tool", "rag", "maintenance"] = "agent"
    #: 进程实例标识（落进 ``runtime.worker.instance_id``，该列唯一）。
    #:
    #: **留空 = 派生** —— 「主机名 + 进程号」。同一台机器上跑两个 Worker
    #: 实例时标识天然不同（同机多实例），且进程重启后自然变化
    #: （新进程就是新实例）。显式配置它是为了**进程重启后找回自己的
    #: Worker 行**（``runtime.worker.instance_id`` 是唯一键）。
    #:
    #: **空串按「未设置」处理** —— 与本模块「空串 = 未设置」的既有口径一致
    #: （环境变量写 ``EA_WORKER_INSTANCE_ID=`` 是「不指定」的惯用写法，
    #: 不该造出一个**空串**实例标识去撞唯一键）。
    worker_instance_id: str | None = None
    #: 单进程并发上限 —— 同时处理的消息条数上限。
    worker_max_concurrency: int = Field(default=4, ge=1)
    #: 租约时长（秒）—— 超过这个时长未续租，执行权即失效。
    worker_lease_ttl_seconds: float = Field(default=60.0, gt=0)
    #: 心跳间隔（秒）—— **必须小于租约时长的一半**。
    #:
    #: **为什么是硬约束**：两次心跳之间租约就会过期，Worker 会在
    #: 自己还活着的时候失权（规格 §12）。
    #:
    #: **为什么校验在「装配期」而不在配置层** —— 该约束与同段的
    #: 「``EA_RABBITMQ_URL`` 未配置时 **Worker 进程**拒绝启动」是**同一个
    #: 作用域**（Worker 进程）。配置层做跨字段校验会让 **API 进程**
    #: 也因一个**它根本不消费**的参数而拒绝启动 —— 炸开的范围比问题大。
    #: 因此该约束由 Worker 装配层承担（``apps/agent_worker/options.py``）。
    worker_heartbeat_interval_seconds: float = Field(default=15.0, gt=0)

    # —— 故障恢复与 Outbox 投递可靠性（Phase 2.0d 切片 D · ADR-0044 / ADR-0045）——
    #
    #: 这七项分属三组：**维护进程的拓扑**、**恢复判定与上限**、
    #: **Outbox 投递退避**。它们都由**进程级配置**收口 ——
    #: 恢复链路是部署形态的一部分（跑几个 Scheduler、扫多宽、投多少），
    #: 不是数据库里的业务配置。
    #:
    #: **命名口径** —— 按规格 §12.2 的**表格**取名
    #: （`EA_MAINTENANCE_*` / `EA_RECOVERY_*` / `EA_OUTBOX_*`）。
    #: ⚠ 规格同节的「改名理由」段说「不另起 `EA_MAINTENANCE_*` 前缀」，
    #: **与表格矛盾**（票据 J21 已记下该冲突，裁决为**以表格为准**）；
    #: 若日后改名，**三处须同改**：本模型、`backend/.env.example`、
    #: `CLAUDE.md` §7.2 的配置项清单。
    #:
    #: 维护队列名（durable）—— 恢复请求事件的消费队列。
    maintenance_queue: str = "ea.maintenance.tasks"
    #: 维护队列的死信队列名。
    maintenance_dead_letter_queue: str = "ea.maintenance.tasks.dlq"
    #: 恢复扫描的周期（秒）—— Scheduler 每隔这么久判一次「谁需要恢复」。
    #:
    #: **不另立「失联宽限期」** —— 判定用的宽限期取**租约时长**
    #: （``EA_WORKER_LEASE_TTL_SECONDS``），与 Worker 失联判定**同一口径**；
    #: 两个互相打架的「失联标准」正是要避免的。
    maintenance_scan_interval_seconds: float = Field(default=30.0, gt=0)
    #: 单个 Task 的**恢复尝试上限**。
    #:
    #: 计数口径是该 Task 的**最大 `agent_run.attempt`**（不加计数列）。
    #: 达上限 ⇒ Task 进入 ``FAILED`` 终态并发 ``TASK_FAILED`` 事件。
    recovery_max_attempts: int = Field(default=3, ge=1)
    #: Outbox 投递退避的**基数**（秒）。
    #:
    #: 退避时长 = ``base × 2^(已失败次数 - 1)``，封顶到
    #: ``EA_OUTBOX_RETRY_MAX_SECONDS``。
    outbox_retry_base_seconds: float = Field(default=2.0, gt=0)
    #: Outbox 投递退避的**封顶**（秒）。
    outbox_retry_max_seconds: float = Field(default=300.0, gt=0)
    #: 单条 Outbox 事件的**最大投递次数**。
    #:
    #: 达上限 ⇒ ``status='FAILED'``（终态）+ 保留 ``last_error``，
    #: **不再自动重投**。
    outbox_max_publish_attempts: int = Field(default=10, ge=1)

    # —— 健康检查 ——
    #: 单次依赖探测的超时边界（秒）。
    #:
    #: **必须有边界**：依赖卡死时探针不能把 API 线程拖住（规格 §3 用户故事 10）。
    #: 超时被归一化为失败原因 ``timeout``，不抛异常、不返回 500。
    health_probe_timeout_seconds: float = Field(default=2.0, gt=0)
    #: 探测结果的缓存 TTL（秒）；``0`` 表示不缓存（每次判定都真实探测）。
    #:
    #: **成功与失败都缓存** —— 故障期间探针不反复打远端，
    #: 避免「用健康检查给故障依赖做持续压测」（规格 §7.3）。
    health_probe_cache_ttl_seconds: float = Field(default=5.0, ge=0)

    # —— 模型接入参数（Phase 1.0 · ADR-0026 D7）——
    #
    # **为什么走进程级配置而不是 ``app.model_config`` 表**：``app.*`` 表是
    # **运行时配置**（模型选择、Prompt、Tool 定义）的 PostgreSQL 事实来源
    # （``CLAUDE.md`` §5.4），其发布与管理流程属 **Phase 6 配置中心**。
    # 本阶段的连接级参数（端点、API Key）性质上更接近「部署形态」
    # （与 ``EA_DATABASE_URL`` 同类），且 Phase 1 完全没有配置发布流程可用。
    # 这是一处**显式提出的阶段性偏离**（ADR-0026 D7）。
    #:
    # **留空 = 未配置**：``model_base_url`` / ``model_name`` 为空**不**是配置错误
    # —— 「模型不可用」是**部署形态**，不是代码缺陷。进程照常启动，
    # 端点在执行期返回 503（规格 §五已确认裁决 #1）。
    #: OpenAI-compatible 端点前缀（形如 ``https://api.example.com/v1``）。
    model_base_url: str = ""
    #: 默认模型标识。
    model_name: str = ""
    #: 模型 API Key。**机密** —— 用 ``SecretStr`` 承载，
    #: 脱敏视图里只会出现 ``***``（``CLAUDE.md`` §4 红线 11）。
    #:
    #: **阶段性裁剪**：``CLAUDE.md`` §4 红线 11 要求「配置中只保存安全引用，
    #: 由 Credential Resolver 解析」。Credential Resolver 属工具系统
    #: （Phase 4），本阶段没有它 —— 因此 Key 只能作为 ``SecretStr`` 环境变量
    #: 承载。它**不会**出现在日志、错误、State 与模型请求体之外的地方。
    model_api_key: SecretStr | None = None
    #: 单次模型调用超时（秒）。
    model_timeout_seconds: float = Field(default=30.0, gt=0)

    # —— Agent 执行上限（Phase 1.0 · ADR-0026 D7）——
    #: LangGraph ``recursion_limit`` —— 图的最大迭代次数。
    #:
    #: **下界是 1** —— 本层不硬编码「图需要几次迭代」：那是**图拓扑**
    #: 的属性（由 :data:`~enterprise_agent.harness.graph.builder.MIN_RECURSION_LIMIT`
    #: 给出），属于 Harness 层的知识。**配置层只保证「正整数」**，
    #: 「够不够跑完这张图」由**装配层**在启动期校验（见
    #: ``application/api/app.py``）—— 配置不足时**启动失败**，
    #: 而不是让每个请求都返回 400。
    agent_max_iterations: int = Field(default=10, ge=1)
    #: 单次 Agent 执行的总超时（秒）。
    agent_execution_timeout_seconds: float = Field(default=120.0, gt=0)
    #: 用户输入 ``query`` 的长度上限。
    agent_max_query_length: int = Field(default=4000, ge=1)

    # —— Checkpointer 连接池（Phase 2.0c · 切片 C · ADR-0042 D11）——
    #
    #: **为什么进配置项** —— ``CLAUDE.md`` §6.1 架构守卫规则八：
    #: 「连接池大小、溢出上限、等待超时等**不得硬编码**」。
    #: Checkpointer 用的是**自己的一套** ``psycopg_pool``（与 SQLAlchemy
    #: 引擎的池**不是同一个**），因此它的池参数同样只能来自进程配置。
    #:
    #: **最小 1** —— 池空着也不影响正确性（首次用时惰性建连）。
    #: **最大 10** —— Checkpointer 的写入极短（每 Task 数十条），
    #: 不需要很大的池；上限存在的意义是「别把连接数放大成资源泄漏」。
    checkpointer_pool_min_size: int = Field(default=1, ge=1)
    #: 见 :attr:`checkpointer_pool_min_size`。
    checkpointer_pool_max_size: int = Field(default=10, ge=1)

    # —— SSE 流式（Phase 2.0c · 切片 C · ADR-0042 D14）——
    #
    #: SSE 连接的**保活间隔**（秒）—— 空闲超过该间隔即发一条注释帧
    #: ``:keepalive``，防止中间代理掐断长连接。
    #:
    #: **为什么是配置项而不是常量** —— 保活间隔与部署形态（反向代理的
    #: 空闲超时）相关，不同部署的代理超时不同。
    #:
    #: **下限是 1 秒** —— 间隔过短会把连接变成「只发注释帧的流量」；
    #: ``0``（禁用保活）在长连接场景下会被代理静默掐断。
    sse_keepalive_seconds: int = Field(default=15, ge=1)

    # —— 认证与令牌（Phase 1.1 · ADR-0037 D5）——
    #
    # **为什么是进程级配置而不是数据库表**：令牌密钥是**部署形态**
    # （一个部署一套），不是业务数据；``app.config_*`` 是 Agent 运行时配置，
    # 语义完全不同（``CLAUDE.md`` §5.4）。
    #: 令牌签名密钥。**机密** —— 用 ``SecretStr`` 承载，脱敏视图里只出现掩码。
    #:
    #: **``production`` 必填且长度 ≥ 32** —— 由模型级规则
    #: ``_rule_production_requires_token_secret`` 守住（拒绝启动）。
    #: 留空 = 未启用令牌身份（开发态身份仍然可用）。
    auth_token_secret: SecretStr | None = None
    #: 令牌有效期（秒）。
    auth_token_ttl_seconds: int = Field(default=3600, ge=60)
    #: 令牌 ``iss`` 声明值 —— 校验时必须一致。
    auth_token_issuer: str = "enterprise-agent"
    #: PBKDF2 迭代次数（口令哈希）。
    #:
    #: 默认 600000 —— OWASP 对 PBKDF2-HMAC-SHA256 的建议值。
    #: 提高它**只影响新口令的哈希耗时**，存量口令按各自哈希串里记录的
    #: 迭代次数校验，不受影响。
    auth_password_hash_iterations: int = Field(default=600000, ge=10000)
    #: 口令最小长度（种子脚本与将来的注册端点使用）。
    auth_password_min_length: int = Field(default=8, ge=1)

    # —— 开发态身份（Phase 1.0 · ADR-0026 D6）——
    #
    # **生产环境禁止配置** —— 由模型级规则
    # ``_rule_production_forbids_dev_identity`` 守住（拒绝启动）。
    #
    # 正式 IAM 登录接入后，这些配置项随之退役。
    #: 开发态租户标识。
    dev_identity_tenant_id: str = ""
    #: 开发态用户标识。
    dev_identity_user_id: str = ""
    #: 开发态角色清单（逗号分隔）。
    dev_identity_roles: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --------------------------------------------------------------------------------------
    # 校验与派生属性
    # --------------------------------------------------------------------------------------

    @field_validator("log_json", "enable_openapi_docs", mode="before")
    @classmethod
    def _blank_as_unset(cls, value: Any) -> Any:
        """把「显式留空」的可选开关还原为 ``None``（由环境自动决定）。

        环境变量的空串已由 ``env_ignore_empty=True`` 统一忽略（见
        :attr:`model_config`）；本校验器覆盖**直接构造** ``Settings`` 时
        传入空串的场景 —— 语义仍然是「不指定」，而不是让 ``bool`` 解析失败。
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_origins(cls, value: Any) -> Any:
        """把 ``EA_CORS_ORIGINS`` 解析成列表。

        环境变量是字符串，运维最自然的写法是逗号分隔；JSON 数组也接受。

        留空视为「未设置」，回落到默认白名单 —— 与其他配置项的空串语义一致
        （空串环境变量统一由 ``env_ignore_empty`` 忽略）。
        """
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return list(DEFAULT_CORS_ORIGINS)
        return _parse_list_text(text, label="EA_CORS_ORIGINS")

    @field_validator("allow_remote_hosts", mode="before")
    @classmethod
    def _parse_allow_remote_hosts(cls, value: Any) -> Any:
        """把 ``EA_ALLOW_REMOTE_HOSTS`` 解析成主机清单。

        逗号分隔为主（运维最自然的写法），JSON 数组也接受。

        留空 = 未设置 = **不放行任何主机** —— 护栏的默认值是「拒绝」，
        不是「放行」。
        """
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return []
        return _parse_list_text(text, label="EA_ALLOW_REMOTE_HOSTS")

    @field_validator("dev_identity_roles", mode="before")
    @classmethod
    def _parse_dev_identity_roles(cls, value: Any) -> Any:
        """把 ``EA_DEV_IDENTITY_ROLES`` 解析成列表。

        与 ``EA_CORS_ORIGINS`` / ``EA_ALLOW_REMOTE_HOSTS`` 同口径：
        逗号分隔为主，JSON 数组也接受。

        留空 = 未设置 = **空角色集** —— 开发态身份可以没有角色。
        """
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return []
        return _parse_list_text(text, label="EA_DEV_IDENTITY_ROLES")

    @field_validator("worker_instance_id", mode="before")
    @classmethod
    def _normalize_worker_instance_id(cls, value: Any) -> Any:
        """把「空串」归一成「未设置」。

        **与本模块的既有口径一致** —— ``EA_WORKER_INSTANCE_ID=`` 是运维
        「不指定」的惯用写法；让它变成一个**空串**实例标识，会去撞
        ``runtime.worker.instance_id`` 的唯一键（所有实例都是空串）。

        :param value: 原始值。
        :return: ``None``（未设置）或**去空白后**的标识。
        """
        if not isinstance(value, str):
            return value
        text = value.strip()
        return text or None

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: SecretStr | None) -> SecretStr | None:
        """校验连接串的**格式** —— 方言 / scheme / host / port / db。

        **只校验格式，不校验可达性** —— 连接串写错必须在启动阶段暴露，
        但数据库此刻是否在线不属于配置层能判断的事（那属于运行期）。
        校验口径与 Redis 侧一致（规格 D8）：**格式五项齐全**才算合法。

        口令在连接串内部，整体由 ``SecretStr`` 承载；这里读取明文仅用于
        取协议头与主机信息，异常信息里**不回显连接串本身**。
        """
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        try:
            parts = urlsplit(raw)
        except ValueError as exc:
            raise ValueError(f"EA_DATABASE_URL 不是合法的连接串: {exc}") from exc
        scheme = parts.scheme.lower()
        if scheme not in ALLOWED_DATABASE_DIALECTS:
            raise ValueError(
                f"EA_DATABASE_URL 只支持 PostgreSQL 方言，收到: {scheme or '（空）'}"
            )
        if not parts.hostname:
            raise ValueError("EA_DATABASE_URL 缺少主机名")
        try:
            port = parts.port
        except ValueError as exc:
            # ``urlsplit`` 的 ``.port`` 在端口非整数 / 越界时抛 CPython 的
            # 通用措辞，这里换成**点名配置项**的说法，便于直接定位。
            raise ValueError(f"EA_DATABASE_URL 的端口不合法: {exc}") from exc
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("EA_DATABASE_URL 的端口必须落在 1..65535")
        if not parts.path.lstrip("/"):
            raise ValueError("EA_DATABASE_URL 缺少库名")
        return value

    @field_validator("redis_url")
    @classmethod
    def _check_redis_url(cls, value: SecretStr | None) -> SecretStr | None:
        """校验 Redis 连接串的**格式**。

        **只校验格式，不校验可达性** —— 连接串写错必须在启动阶段暴露，
        但 Redis 此刻是否在线不属于配置层能判断的事（那属于运行期）。
        与数据库连接串的校验口径一致（ADR-0022 D5 / Spec D2）。

        校验规则由 :func:`parse_redis_url` 统一实现 —— 配置层与连接层
        **共用同一份口径**，避免两处校验悄悄漂移。

        口令在连接串内部，整体由 ``SecretStr`` 承载；异常信息里
        **不回显连接串本身**，因此口令不会进入日志与异常栈。
        """
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        parse_redis_url(raw)
        return value

    @field_validator("rabbitmq_url")
    @classmethod
    def _check_rabbitmq_url(cls, value: SecretStr | None) -> SecretStr | None:
        """校验 RabbitMQ 连接串的**格式**。

        **只校验格式，不校验可达性** —— 与数据库 / Redis 连接串的
        校验口径一致（ADR-0022 D5 / ADR-0024 D4）：连接串写错必须在启动
        阶段暴露，但 Broker 此刻是否在线不属于配置层能判断的事。

        校验规则由 :func:`parse_rabbitmq_url` 统一实现 —— 配置层与连接层
        **共用同一份口径**，避免两处校验悄悄漂移。

        口令在连接串内部，整体由 ``SecretStr`` 承载；异常信息里
        **不回显连接串本身**，因此口令不会进入日志与异常栈。
        """
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        parse_rabbitmq_url(raw)
        return value

    @model_validator(mode="wrap")
    @classmethod
    def _validate_and_aggregate(cls, data: Any, handler: Any) -> Settings:
        """校验失败时**脱敏**并**聚合**全部错误。

        **为什么需要这一层**：

        1. **脱敏** —— ``model_config`` 的 ``hide_input_in_errors=True``
           只影响 ``str(异常)``；``ValidationError.errors()`` / ``.json()``
           仍带明文连接串（含口令）—— 而异常处理器与日志记录的恰恰是
           这两个形态。机密字段的判定**按字段类型**（见
           :func:`is_secret_field`）—— 新增机密字段无需登记即可被脱敏。
        2. **聚合** —— pydantic 的模型级校验器只在字段全部合法后才运行，
           字段一旦出错，模型级规则**根本没被执行**。本层在字段级错误
           存在时仍按原始值求值模型级规则，两类错误**一次性**报出
           （规格 D8「多错聚合」）。

        **异常类型不变**（仍是 ``ValidationError``），调用方无需感知差异。
        """
        try:
            instance = cast(Settings, handler(data))
        except ValidationError as exc:
            raise _aggregate_validation_error(exc, cls, data) from None
        rule_errors = _collect_rule_errors(_instance_view(cls, instance))
        if rule_errors:
            raise ValidationError.from_exception_data(
                cls.__name__, _rule_details(rule_errors)
            ) from None
        return instance

    def redacted(self) -> dict[str, Any]:
        """返回**保证不含明文**的可打印配置视图。

        * **机密字段**（按类型判定）→ :data:`REDACTED_MASK`；
          未配置（``None``）时保持 ``None`` —— 「配没配」是有效诊断信息。
        * **非机密字段** → **原样保留** —— 整份抹掉就没有诊断价值
          （端口、日志级别、白名单都要能看见）。
        * **嵌套模型** → 递归生成同样的视图。

        用于启动日志、诊断输出与错误上报。

        **按运行期实际类型判定**（``type(self)``）—— 派生模型新增的
        机密字段同样受保护。

        实现**委托共享契约** :func:`redacted_view` —— 视图的生成规则
        与脱敏契约同源，不会出现「判定是一套、渲染是另一套」。
        """
        return redacted_view(self, SUPPLEMENTARY_SECRET_FIELDS)

    # —— 派生属性：把「按环境不同」的判断收敛到一处 ——

    @property
    def is_production(self) -> bool:
        """是否生产环境。"""
        return self.environment is Environment.PRODUCTION

    @property
    def use_json_logging(self) -> bool:
        """是否使用 JSON 结构化日志（默认仅生产环境开启）。"""
        if self.log_json is not None:
            return self.log_json
        return self.is_production

    @property
    def openapi_docs_enabled(self) -> bool:
        """是否开放 OpenAPI 文档（默认仅生产环境关闭）。"""
        if self.enable_openapi_docs is not None:
            return self.enable_openapi_docs
        return not self.is_production

    @property
    def include_error_details(self) -> bool:
        """错误响应是否附带内部细节。

        生产环境**恒为 False** —— 内部诊断信息只进日志，不进响应
        （``CLAUDE.md`` §4 红线 14）。
        """
        return not self.is_production


__all__ = [
    "ALLOWED_DATABASE_DIALECTS",
    "DEFAULT_CORS_ORIGINS",
    "LOCAL_HOSTS",
    "MODEL_LEVEL_RULES",
    "Environment",
    "Settings",
]
