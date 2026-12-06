"""脱敏契约的单元测试（Phase 0.5F-01 · EA-05F01-T01 · Issue #55）。

覆盖三条契约：

1. **凭据一律以 ``***`` 代替**；
2. **无法安全脱敏时返回安全占位符** —— 绝不抛裸异常、绝不回显原文；
3. **机密字段由类型决定** —— 类型为机密类型的字段自动受保护，
   无需任何登记（新增字段忘记登记 = 不可能泄露）。

只测**外部可观察行为**（返回值、异常形态），不测 pydantic 内部实现。
"""

from __future__ import annotations

from typing import Annotated, Any, cast

import pytest
from pydantic import BaseModel, SecretStr, ValidationError, field_validator
from sqlalchemy.engine import make_url

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.redaction import (
    CREDENTIAL_KEYS,
    REDACTED_MASK,
    UNREDACTABLE,
    is_secret_annotation,
    is_secret_field,
    is_secret_path,
    redact_connection_url,
    redact_connection_urls_in_text,
    redacted_view,
)
from enterprise_agent.infrastructure.redis import client as redis_client

pytestmark = [pytest.mark.unit, pytest.mark.security]


# --------------------------------------------------------------------------------------
# 契约一：凭据一律以 *** 代替
# --------------------------------------------------------------------------------------


def test_连接串口令被掩码() -> None:
    脱敏 = redact_connection_url("postgresql://tester:超长口令@127.0.0.1:5432/enterprise_agent")

    assert "超长口令" not in 脱敏
    assert REDACTED_MASK in 脱敏
    assert "127.0.0.1" in 脱敏
    assert "5432" in 脱敏
    assert "enterprise_agent" in 脱敏


def test_无凭据的连接串保持原样() -> None:
    assert redact_connection_url("redis://127.0.0.1:16379/0") == "redis://127.0.0.1:16379/0"


def test_口令中的百分号编码不会残留() -> None:
    """口令被 URL 编码后仍不得以任何形态出现。"""
    脱敏 = redact_connection_url("redis://:p%40ss%3Aword@127.0.0.1:16379/0")

    assert "p%40ss" not in 脱敏
    assert "p@ss" not in 脱敏
    assert REDACTED_MASK in 脱敏


def test_IPv6地址的脱敏保留方括号() -> None:
    脱敏 = redact_connection_url("redis://:绝密口令@[::1]:16379/0")

    assert "绝密口令" not in 脱敏
    assert "[::1]" in 脱敏
    assert ":16379" in 脱敏


def test_用户名同样不外泄() -> None:
    """用户名本身也是凭据 —— 不得出现在可打印形态里。"""
    脱敏 = redact_connection_url("redis://acluser:绝密口令@127.0.0.1:16379/0")

    assert "acluser" not in 脱敏
    assert "绝密口令" not in 脱敏


# --------------------------------------------------------------------------------------
# 契约二：无法安全脱敏时返回安全占位符
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "非法连接串",
    [
        "redis://:绝密口令@127.0.0.1:99999/0",
        "redis://:绝密口令@127.0.0.1:notaport/0",
    ],
)
def test_非法端口返回兜底串且不泄露口令(非法连接串: str) -> None:
    脱敏 = redact_connection_url(非法连接串)

    assert 脱敏 == UNREDACTABLE
    assert "绝密口令" not in 脱敏


def test_空串返回空串() -> None:
    assert redact_connection_url("") == ""
    assert redact_connection_url("   ") == ""


def test_不是连接串的输入不回显原文() -> None:
    """既无协议也无主机 —— 无从脱敏，此时**不回显原文**。

    原文完全可能长得像口令（「回显即等于没脱敏」）。
    """
    脱敏 = redact_connection_url("绝密口令")

    assert 脱敏 == UNREDACTABLE
    assert "绝密口令" not in 脱敏


def test_脱敏函数永不抛异常() -> None:
    """脱敏出口用于诊断 —— 任何输入都不能让它自己抛出裸异常。"""
    for 候选 in ("", "   ", "://", "redis://", "redis://:@", "not a url at all", "a" * 500):
        脱敏 = redact_connection_url(候选)
        assert isinstance(脱敏, str)


def test_文本里的连接串被脱敏() -> None:
    """文本中夹带的连接串 → 逐个换成脱敏形态，口令不外泄。"""
    脱敏 = redact_connection_urls_in_text(
        "连接失败 amqp://user:明文口令@host:5672/vhost，重试 3 次"
    )

    assert "明文口令" not in 脱敏
    assert "amqp://" in 脱敏
    assert "host:5672" in 脱敏
    assert "重试 3 次" in 脱敏


def test_文本脱敏是协议无关的() -> None:
    """**只认形状，不认协议** —— 调用方无需知道自己在处理哪种协议。"""
    脱敏 = redact_connection_urls_in_text(
        "redis://admin:另一处明文口令@cache:6379/0 与 https://example.com/doc"
    )

    assert "另一处明文口令" not in 脱敏
    assert "https://example.com/doc" in 脱敏


def test_文本里没有连接串时原样返回() -> None:
    """不含连接串的文本 → **原样**返回（不做任何改写）。"""
    原文 = "普通错误：连接被拒绝"

    assert redact_connection_urls_in_text(原文) == 原文


def test_文本脱敏永不抛异常() -> None:
    """脱敏出口用于诊断 —— 任何输入都不能让它自己抛出裸异常。"""
    for 候选 in ("", "   ", "://", "amqp://", "amqp://:@", "不是 url", "a" * 500):
        脱敏 = redact_connection_urls_in_text(候选)
        assert isinstance(脱敏, str)


# --------------------------------------------------------------------------------------
# 契约三：机密字段由类型决定
# --------------------------------------------------------------------------------------


class _含机密字段的模型(BaseModel):
    """测试用模型 —— 模拟「新增了一个机密字段但忘了登记」的场景。"""

    普通字段: str = "普通"
    机密字段: SecretStr = SecretStr("机密值")
    可空机密字段: SecretStr | None = None


class _仅普通字段的模型(BaseModel):
    普通字段: str = "普通"


def test_机密字段由类型自动识别() -> None:
    """**未登记进任何清单**的机密字段同样被识别。"""
    assert is_secret_field("机密字段", _含机密字段的模型) is True
    assert is_secret_field("可空机密字段", _含机密字段的模型) is True
    assert is_secret_field("普通字段", _含机密字段的模型) is False


def test_补充清单可以覆盖类型判定() -> None:
    """类型不是机密、但内容仍需脱敏的字段 —— 由补充清单登记。"""
    assert is_secret_field("普通字段", _仅普通字段的模型) is False
    assert is_secret_field("普通字段", _仅普通字段的模型, extra_names=("普通字段",)) is True


def test_未知字段名不判为机密() -> None:
    assert is_secret_field("根本不存在的字段", _仅普通字段的模型) is False


def test_现有配置模型的机密字段判定与实际一致() -> None:
    assert is_secret_field("database_url", Settings) is True
    assert is_secret_field("redis_url", Settings) is True
    assert is_secret_field("log_level", Settings) is False


#: 各机密字段的**合法**取值样本 —— 用于断言「已配置」形态。
_机密字段样本: dict[str, str] = {
    "database_url": "postgresql://tester:绝密口令@127.0.0.1:5432/db",
    "redis_url": "redis://:绝密口令@127.0.0.1:6379/0",
    # Phase 2.0b 切片 B · ADR-0034 D4 —— RabbitMQ 连接串。
    "rabbitmq_url": "amqp://tester:绝密口令@127.0.0.1:5672/",
    # Phase 1.0 · ADR-0026 D7 —— 模型 API Key（无格式校验，故无非法样本）。
    "model_api_key": "绝密口令",
    # Phase 1.1 · ADR-0037 D5 —— 令牌签名密钥（不透明字符串，无非法样本）。
    "auth_token_secret": "绝密口令",
}

#: 各机密字段的**非法**取值样本 —— 用于断言校验失败路径不回显明文。
#:
#: **只覆盖有格式校验的字段** —— ``model_api_key`` 是不透明字符串，
#: 无法用自己的取值触发失败；那条路径由下面的「构造必然失败」用例覆盖。
_机密字段非法样本: dict[str, str] = {
    "database_url": "mysql://tester:绝密口令@127.0.0.1:3306/db",
    "redis_url": "http://tester:绝密口令@127.0.0.1:6379/0",
    "rabbitmq_url": "http://tester:绝密口令@127.0.0.1:5672/",
}


def _全部机密字段名() -> list[str]:
    """列出模型里**全部**机密字段（按类型判定，不靠任何清单）。"""
    return [
        字段名
        for 字段名 in Settings.model_fields
        if is_secret_field(字段名, Settings)
    ]


@pytest.mark.parametrize("字段名", _全部机密字段名())
def test_每个机密字段在可打印视图里都是掩码(字段名: str) -> None:
    """**逐个**机密字段断言 —— 漏掉一个就是一处泄露点。

    字段名从模型**自动枚举**得出 —— 新增机密字段无需在本测试登记：
    枚举是自动的，漏登记的字段不会被静默放过（只会因缺少样本而报错，
    那正是「新增字段忘了纳入守护」的信号）。
    """
    配置 = Settings(**cast(Any, {字段名: _机密字段样本[字段名]}))

    视图 = 配置.redacted()

    assert 视图[字段名] == REDACTED_MASK
    assert "绝密口令" not in str(视图)


@pytest.mark.parametrize("字段名", _全部机密字段名())
def test_每个机密字段未配置时保持None(字段名: str) -> None:
    """未配置 ≠ 已脱敏 —— 抹成同一个形态会丢掉「配没配」这条信息。"""
    视图 = Settings().redacted()

    assert 视图[字段名] is None


@pytest.mark.parametrize("字段名", _全部机密字段名())
def test_每个机密字段校验失败都不回显明文(字段名: str) -> None:
    """**逐个**机密字段的校验失败路径都不得回显输入值。

    异常文本 / 错误明细 / 序列化三种形态逐一断言 —— 日志实际记录的
    是后两者，只断言 ``str(exc)`` 会漏掉真正的泄露点。

    **强制失败的路径与该字段无关**：production 环境下的
    「CORS 通配来源 + 携带凭据」模型级规则必定触发，而那条路径的
    ``input`` 是**整份输入字典**（含本字段的明文）—— 正是最易泄露处。
    """
    明文 = "绝密口令"

    with pytest.raises(ValidationError) as 异常:
        Settings(
            environment="production",
            cors_origins=["*"],
            cors_allow_credentials=True,
            **cast(Any, {字段名: _机密字段样本[字段名]}),
        )

    assert 明文 not in str(异常.value)
    assert 明文 not in 异常.value.json()
    assert all(明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())


@pytest.mark.parametrize("字段名", sorted(_机密字段非法样本))
def test_每个有格式校验的机密字段自身失败亦不回显明文(字段名: str) -> None:
    """该字段**自身**校验失败时，异常形态里同样不含明文。"""
    明文 = "绝密口令"

    with pytest.raises(ValidationError) as 异常:
        Settings(**cast(Any, {字段名: _机密字段非法样本[字段名]}))

    assert 明文 not in str(异常.value)
    assert 明文 not in 异常.value.json()
    assert all(明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())


# --------------------------------------------------------------------------------------
# 契约三（续）：类型判定原语与路径判定
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("注解", "期望"),
    [
        (SecretStr, True),
        (SecretStr | None, True),
        (Annotated[SecretStr, "元数据"], True),
        (list[SecretStr], True),
        (dict[str, SecretStr], True),
        (str, False),
        (int | None, False),
        (Annotated[str, "元数据"], False),
        (list[str], False),
        (dict[str, int], False),
    ],
)
def test_类型判定原语覆盖各类注解形态(注解: Any, 期望: bool) -> None:
    """类型驱动判定的**唯一入口** —— 各类注解形态的判定结果必须明确。

    ``Annotated`` 形态单独覆盖：pydantic 会把模型字段里的 ``Annotated``
    剥离掉，经模型字段走到的永远是「已剥离」形态 —— 只有直接判定
    原语才测得到这一支。
    """
    assert is_secret_annotation(注解) is 期望


def test_类型判定原语对无类型信息返回否() -> None:
    """类型信息缺失时**不得**默认判为机密 —— 那会把正常字段全抹掉。"""
    assert is_secret_annotation(None) is False
    assert is_secret_annotation(Any) is False


class _内层模型(BaseModel):
    """嵌套模型 —— 机密字段位于下一层。"""

    机密字段: SecretStr = SecretStr("明文")
    普通字段: str = "普通"


class _外层模型(BaseModel):
    """含嵌套模型与嵌套模型列表的外层。"""

    内层: _内层模型 = _内层模型()
    条目列表: list[_内层模型] = []
    键值表: dict[str, _内层模型] = {}
    普通字段: str = "普通"


@pytest.mark.parametrize(
    ("路径", "期望"),
    [
        # 路径落在机密字段上 → 机密
        (("内层", "机密字段"), True),
        # 路径落在嵌套模型的具体非机密字段上 → 非机密
        # （此时 ``input`` 就是那个字段的值，不含机密）
        (("内层", "普通字段"), False),
        # 路径在嵌套模型上终止 → 机密（``input`` 是整个嵌套模型的字典）
        (("内层",), True),
        # 列表元素：下标被跳过，继续在元素模型里判定
        (("条目列表", 0, "机密字段"), True),
        (("条目列表", 0), True),
        (("条目列表", 0, "普通字段"), False),
        # 字典容器：键名与字段名无从区分 → 保守判定
        (("键值表", "任意键", "机密字段"), True),
        (("键值表", "任意键"), True),
        # 顶层非机密字段
        (("普通字段",), False),
        # 未声明的字段名 → 非机密
        (("根本不存在的字段",), False),
    ],
)
def test_路径判定沿模型树下钻(路径: tuple[Any, ...], 期望: bool) -> None:
    """机密字段可能位于**嵌套模型**里 —— 只看路径首段会判漏。

    判定结果直接决定校验异常的 ``input`` 是否脱敏 —— 判漏即泄露。
    """
    assert is_secret_path(_外层模型, 路径) is 期望


def test_路径判定受补充清单影响() -> None:
    """补充清单登记的字段同样判为机密。"""
    assert is_secret_path(_外层模型, ("普通字段",), extra_names=("普通字段",)) is True


class _必填内层模型(BaseModel):
    """含**必填**字段的嵌套模型 —— 用来触发 ``missing`` 类错误。"""

    机密字段: SecretStr
    必填字段: str


@pytest.mark.parametrize(
    ("路径", "期望"),
    [
        # ``missing`` 的 ``input`` 是**父级的整个值** —— 父级含机密字段 → 机密
        (("内层", "必填字段"), True),
        (("条目列表", 0, "必填字段"), True),
        (("键值表", "任意键", "必填字段"), True),
        # 顶层缺失：``input`` 是整份输入字典 → 机密
        (("必填字段",), True),
    ],
)
def test_缺失类错误按父级判定(路径: tuple[Any, ...], 期望: bool) -> None:
    """``missing`` 类的 ``input`` 是**父级的整个值** —— 含同级机密字段明文。

    只按路径判定会把它判成「非机密」而保留原值 —— **明文随异常泄出**。
    因此 ``missing`` 必须单独按**父级模型**判定。
    """
    assert is_secret_path(_外层模型, 路径, error_type="missing") is 期望


@pytest.mark.parametrize(
    ("路径", "期望"),
    [
        # 非 ``missing`` 的类型错误 —— ``input`` 只是**该字段的值**，
        # 不含机密 → 判为非机密（保留原值，诊断信息不丢）
        (("内层", "普通字段"), False),
        (("普通字段",), False),
    ],
)
def test_非缺失类错误仍按路径判定(路径: tuple[Any, ...], 期望: bool) -> None:
    """``missing`` 的保守判定**不得外溢**到其他错误类型。

    其他错误类型的 ``input`` 就是该字段的值 —— 一律脱敏会让
    「哪一项配错了」这条诊断信息也一并消失。
    """
    assert is_secret_path(_外层模型, 路径, error_type="int_parsing") is 期望


def test_缺失类错误的输入形态是父级整体值() -> None:
    """钉住本模块判定逻辑所依赖的 **pydantic 行为**。

    ``missing`` 的 ``input`` 是**父级的整个值**（含同级机密字段明文），
    而类型错误的 ``input`` 只是**该字段的值**。两者形态不同 → 判定口径
    必须不同。本用例一旦失败，说明 pydantic 行为变了，本模块的
    ``error_type`` 分支需要重新评估。
    """
    with pytest.raises(ValidationError) as 异常:
        _必填内层模型.model_validate({"机密字段": "明文机密值"})

    错误 = 异常.value.errors()[0]
    assert 错误["type"] == "missing"
    assert 错误["loc"] == ("必填字段",)
    assert 错误["input"] == {"机密字段": "明文机密值"}


class _含必填内层的配置(Settings):
    """含必填嵌套模型的配置 —— 用来观察 ``missing`` 场景的端到端脱敏。"""

    内层: _必填内层模型


def test_缺失字段时同级机密字段明文不外泄() -> None:
    """端到端：``missing`` 场景下异常的三种形态都不含明文。

    这是本模块最容易漏的一处 —— ``missing`` 的 ``input`` 携带的是
    **整个父级字典**，而不是缺失字段本身。
    """
    with pytest.raises(ValidationError) as 异常:
        _含必填内层的配置(内层={"机密字段": "明文机密值"})

    明文 = "明文机密值"
    assert 明文 not in str(异常.value)
    assert 明文 not in 异常.value.json()
    assert all(明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())


def test_缺失字段时错误仍可定位() -> None:
    """脱敏不得破坏**可定位性** —— ``loc`` 必须原样保留。"""
    with pytest.raises(ValidationError) as 异常:
        _含必填内层的配置(内层={"机密字段": "明文机密值"})

    错误 = 异常.value.errors()[0]
    assert 错误["loc"] == ("内层", "必填字段")
    assert 错误["type"] == "missing"


def test_两侧用户名口径差异被有意保留() -> None:
    """数据库侧保留用户名、Redis 侧去掉用户名 —— **有意保留**的差异。

    本契约统一的是「掩码形态」（``***``）与「兜底行为」（安全占位符），
    **不是**「掩掉哪些组成部分」—— 后者由各侧的权威能力决定：
    SQLAlchemy 的 ``hide_password=True`` 只掩码口令，
    而 Redis 的 ACL 用户名即身份，保留它等于保留了「谁在访问」。
    """
    库侧 = make_url("postgresql://acluser:绝密口令@127.0.0.1:5432/db").render_as_string(
        hide_password=True
    )
    assert "acluser" in 库侧
    assert "绝密口令" not in 库侧

    红侧 = redact_connection_url("redis://acluser:绝密口令@127.0.0.1:6379/0")
    assert "acluser" not in 红侧
    assert "绝密口令" not in 红侧


def test_凭据型键集合只有一份共享定义() -> None:
    """连接池掩码用的键集合必须与共享定义是**同一个对象**。

    两处各列一份 → 将来新增凭据型参数只改了一处 = 一处新的泄露点。

    经 ``__dict__`` 取值而非直接属性访问 —— 连接层**不**把该集合
    作为自己的公开 API 再导出一次（那等于又开了一个可被另立定义的口子）。
    """
    assert redis_client.__dict__["CREDENTIAL_KEYS"] is CREDENTIAL_KEYS


# --------------------------------------------------------------------------------------
# 可打印配置视图
# --------------------------------------------------------------------------------------


class _扩展配置(Settings):
    """模拟「新增了一个机密字段」—— 未登记进任何清单。"""

    新增机密字段: SecretStr | None = None

    @field_validator("新增机密字段")
    @classmethod
    def _拒绝坏值(cls, value: SecretStr | None) -> SecretStr | None:
        """让该字段**能**校验失败 —— 否则无从观察异常路径的脱敏。"""
        if value is not None and "坏值" in value.get_secret_value():
            raise ValueError("机密值非法")
        return value


def test_可打印视图里机密项为掩码() -> None:
    配置 = Settings(database_url="postgresql://tester:超长口令@127.0.0.1:5432/db")

    视图 = 配置.redacted()

    assert 视图["database_url"] == REDACTED_MASK
    assert "超长口令" not in str(视图)


def test_可打印视图保留非机密项() -> None:
    """非机密项**原样保留** —— 整份抹掉就没有诊断价值。"""
    配置 = Settings(log_level="DEBUG", port=9999)

    视图 = 配置.redacted()

    assert 视图["log_level"] == "DEBUG"
    assert 视图["port"] == 9999


def test_可打印视图区分未配置与已脱敏() -> None:
    """未配置的机密项保持 ``None`` —— 抹成掩码就丢了「配没配」这条信息。"""
    视图 = Settings().redacted()

    assert 视图["database_url"] is None
    assert 视图["redis_url"] is None


def test_未登记的新增机密字段同样被掩码() -> None:
    """类型驱动 —— 忘记登记也不可能泄露。"""
    配置 = _扩展配置(新增机密字段="明文机密值")

    视图 = 配置.redacted()

    assert 视图["新增机密字段"] == REDACTED_MASK
    assert "明文机密值" not in str(视图)


def test_嵌套模型里的机密字段同样被掩码() -> None:
    """嵌套里的机密字段同样是明文 —— 只处理顶层等于没处理。"""
    配置 = _外层模型(内层=_内层模型(机密字段="嵌套明文"))

    视图 = redacted_view(配置)

    assert 视图["内层"]["机密字段"] == REDACTED_MASK
    assert "嵌套明文" not in str(视图)


def test_嵌套模型列表里的机密字段同样被掩码() -> None:
    """列表元素里的嵌套模型同样递归处理。"""
    配置 = _外层模型(条目列表=[_内层模型(机密字段="列表明文")])

    视图 = redacted_view(配置)

    assert 视图["条目列表"][0]["机密字段"] == REDACTED_MASK
    assert "列表明文" not in str(视图)


def test_嵌套模型字典里的机密字段同样被掩码() -> None:
    """字典容器的值是嵌套模型 —— 同样递归处理。"""
    配置 = _外层模型(键值表={"某键": _内层模型(机密字段="字典明文")})

    视图 = redacted_view(配置)

    assert 视图["键值表"]["某键"]["机密字段"] == REDACTED_MASK
    assert "字典明文" not in str(视图)


def test_可打印视图不返回原对象() -> None:
    """视图是**副本** —— 不能成为改动配置的旁路。"""
    配置 = _外层模型(条目列表=[_内层模型(机密字段="列表明文")])

    视图 = redacted_view(配置)
    视图["条目列表"].append(_内层模型())

    assert len(配置.条目列表) == 1


# --------------------------------------------------------------------------------------
# 校验异常的三种形态
# --------------------------------------------------------------------------------------


def test_校验异常的三种形态均不含明文() -> None:
    """异常**文本 / 错误明细 / 序列化**三种形态都不得含明文机密。"""
    with pytest.raises(ValidationError) as 异常:
        Settings(redis_url="redis://:绝密口令@127.0.0.1:6379/99")

    明文 = "绝密口令"
    assert 明文 not in str(异常.value)
    assert 明文 not in 异常.value.json()
    assert all(明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())


def test_未登记的新增机密字段在校验异常里也被脱敏() -> None:
    """新增的机密字段在校验失败时同样不得回显。"""
    with pytest.raises(ValidationError) as 异常:
        _扩展配置(新增机密字段="明文机密坏值")

    明文 = "明文机密坏值"
    assert 明文 not in str(异常.value)
    assert 明文 not in 异常.value.json()
    assert all(明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())
