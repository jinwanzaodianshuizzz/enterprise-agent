"""进程级配置入口（``Settings``）。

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
"""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Annotated, Any, cast
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_core import InitErrorDetails, PydanticCustomError
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from enterprise_agent.infrastructure.redaction import (
    REDACTED_MASK,
    is_secret_field,
    redact_secret,
)
from enterprise_agent.infrastructure.redis.client import parse_redis_url

#: 默认允许的前端来源 —— 开发环境前端地址（Vue dev server）。
DEFAULT_CORS_ORIGINS: list[str] = ["http://localhost:5173"]

#: ``EA_DATABASE_URL`` 允许的方言前缀。
#: ``postgres://`` 是历史写法，一并接受（规范化在
#: :mod:`enterprise_agent.infrastructure.database.engine` 中完成）。
ALLOWED_DATABASE_DIALECTS = frozenset({"postgresql", "postgres", "postgresql+psycopg"})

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
#: 因此在 :meth:`Settings._sanitize_validation_error` 里统一改写。
SUPPLEMENTARY_SECRET_FIELDS: frozenset[str] = frozenset()


def sanitize_validation_error(
    exc: ValidationError,
    model: type[BaseSettings] | None = None,
) -> ValidationError:
    """把校验错误里的**机密输入值**换成占位符。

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
    * **其余字段**：``type`` / ``loc`` / ``msg`` / ``ctx`` / ``url``
      **原样保留** —— 例如 ``greater_than_equal`` 的阈值 ``ctx``
      （``{"ge": 1}``）是有效的诊断信息，不该因为脱敏而丢失。

    :param exc: 原始校验错误。
    :param model: 字段所属的模型类（用于类型驱动的机密判定）；
        ``None`` 时按本模块的 :class:`Settings` 处理。
    :return: 输入值已脱敏的等价错误。
    """
    target_model = model if model is not None else Settings
    details: list[InitErrorDetails] = []
    for err in exc.errors():
        loc = tuple(err.get("loc", ()))
        field_name = loc[0] if loc else None
        is_secret = not loc or (
            isinstance(field_name, str)
            and is_secret_field(field_name, target_model, SUPPLEMENTARY_SECRET_FIELDS)
        )
        if is_secret:
            details.append(
                InitErrorDetails(
                    type=PydanticCustomError(err["type"], err["msg"]),
                    loc=loc,
                    input=REDACTED_MASK,
                )
            )
        else:
            details.append(
                InitErrorDetails(
                    type=err["type"],
                    loc=loc,
                    input=err.get("input"),
                    ctx=err.get("ctx") or {},
                )
            )
    return ValidationError.from_exception_data(exc.title, details)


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

    # ------------------------------------------------------------------
    # 校验与派生属性
    # ------------------------------------------------------------------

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
        if text.startswith("["):
            try:
                return json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"EA_CORS_ORIGINS 不是合法的 JSON 数组: {exc}") from exc
        return [item.strip() for item in text.split(",") if item.strip()]

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: SecretStr | None) -> SecretStr | None:
        """校验连接串的方言。

        **只校验方言，不校验可达性** —— 连接串写错必须在启动阶段暴露，
        但数据库此刻是否在线不属于配置层能判断的事（那属于运行期）。

        口令在连接串内部，整体由 ``SecretStr`` 承载；这里读取明文仅用于
        取协议头，异常信息里**不回显连接串本身**。
        """
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        if not raw:
            return None
        try:
            scheme = urlsplit(raw).scheme.lower()
        except ValueError as exc:
            raise ValueError(f"EA_DATABASE_URL 不是合法的连接串: {exc}") from exc
        if scheme not in ALLOWED_DATABASE_DIALECTS:
            raise ValueError(
                f"EA_DATABASE_URL 只支持 PostgreSQL 方言，收到: {scheme or '（空）'}"
            )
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

    @model_validator(mode="after")
    def _validate_production_cors(self) -> Settings:
        """生产环境禁止「通配来源 + 携带凭据」组合。

        浏览器规范下二者并存会被拒绝，且等于放弃了来源校验 ——
        生产环境必须显式白名单（ADR-0020 D7）。
        """
        if (
            self.environment is Environment.PRODUCTION
            and "*" in self.cors_origins
            and self.cors_allow_credentials
        ):
            raise ValueError("生产环境禁止 CORS 通配来源与携带凭据同时开启（ADR-0020 D7）")
        return self

    @model_validator(mode="after")
    def _validate_production_database(self) -> Settings:
        """生产环境必须配置数据库连接串。

        没有连接串的进程在生产上是「起得来但一查就炸」——
        不如在启动阶段直接拒绝（ADR-0022 D2）。
        """
        if self.is_production and self.database_url is None:
            raise ValueError("生产环境必须配置 EA_DATABASE_URL（ADR-0022 D2）")
        return self

    @model_validator(mode="wrap")
    @classmethod
    def _sanitize_validation_error(cls, data: Any, handler: Any) -> Settings:
        """校验失败时**脱敏机密字段的输入值**。

        **为什么需要这一层**：``model_config`` 的 ``hide_input_in_errors=True``
        只影响 ``str(异常)``；``ValidationError.errors()`` / ``.json()``
        仍带明文连接串（含口令）—— 而异常处理器与日志记录的恰恰是这两个形态。

        本校验器捕获整轮校验抛出的 :class:`ValidationError`，
        经 :func:`sanitize_validation_error` 重建一份脱敏版本再抛出：
        **异常类型不变**（仍是 ``ValidationError``），调用方无需感知差异。

        **判定按字段类型**（见 :func:`is_secret_field`）——
        新增机密字段无需登记即可被脱敏；``cls`` 传入以支持派生模型
        自己的机密字段。
        """
        try:
            return cast(Settings, handler(data))
        except ValidationError as exc:
            raise sanitize_validation_error(exc, cls) from None

    def redacted(self) -> dict[str, Any]:
        """返回**保证不含明文**的可打印配置视图。

        * **机密字段**（按类型判定）→ :data:`REDACTED_MASK`；
          未配置（``None``）时保持 ``None`` —— 「配没配」是有效诊断信息。
        * **非机密字段** → **原样保留** —— 整份抹掉就没有诊断价值
          （端口、日志级别、白名单都要能看见）。

        用于启动日志、诊断输出与错误上报。

        **按运行期实际类型判定**（``type(self)``）—— 派生模型新增的
        机密字段同样受保护。
        """
        view: dict[str, Any] = {}
        for field_name in type(self).model_fields:
            value = getattr(self, field_name, None)
            if is_secret_field(field_name, type(self), SUPPLEMENTARY_SECRET_FIELDS):
                view[field_name] = redact_secret(value)
            elif isinstance(value, list):
                # 列表**复制一份** —— 视图不该成为改动配置的旁路
                view[field_name] = list(value)
            else:
                view[field_name] = value
        return view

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


__all__ = ["ALLOWED_DATABASE_DIALECTS", "DEFAULT_CORS_ORIGINS", "Environment", "Settings"]
