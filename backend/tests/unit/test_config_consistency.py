"""配置一致性守护（Phase 0.5F-01 · EA-05F01-T06 · Issue #60）。

把三条长期靠**人眼**维持的约定变成 CI 兜住：

1. **配置模型与配置模板必须同步** —— 新增配置项忘了更新模板，测试立刻失败；
2. **机密项绝不外泄** —— 全部机密字段**逐个**断言，而非抽查一两个；
3. **配置入口唯一** —— 任何模块自己去读环境变量，静态判定立刻判违规
   （静态判定见 :mod:`tests.unit.test_architecture_imports` 的规则七）。

**模板定位以仓库根为锚点**（:data:`tests.settings.REPO_ROOT`）——
不依赖当前工作目录，用例在任何目录下跑都指向同一份模板。

只断言**外部可观察行为**：模板内容、构造结果、错误形态、脱敏输出。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.redaction import is_secret_annotation, is_secret_field

from ..settings import REPO_ROOT

pytestmark = pytest.mark.unit

#: 应用侧配置模板（入库；真实 ``.env`` 不入库）。
应用模板路径 = REPO_ROOT / "backend" / ".env.example"

#: 模板里「一行一条赋值」的形态 —— ``EA_XXX=`` 或 ``# EA_XXX=``（注释掉的可选项）。
_赋值行 = re.compile(r"^(EA_[A-Z0-9_]+)=")


def _模型变量名() -> dict[str, str]:
    """由**模型**推出环境变量名 —— 变量名与字段名严格一一对应。"""
    return {字段名: f"EA_{字段名.upper()}" for 字段名 in Settings.model_fields}


def _模板赋值(模板文本: str) -> set[str]:
    """取模板里出现的**全部**环境变量名（注释掉的可选项同样计入）。

    **只看赋值行** —— 注释正文里顺带提到的变量名不算「模板里配了这一项」。
    """
    名字: set[str] = set()
    for 行 in 模板文本.splitlines():
        文本 = 行.strip()
        if 文本.startswith("#"):
            文本 = 文本.lstrip("#").strip()
        匹配 = _赋值行.match(文本)
        if 匹配:
            名字.add(匹配.group(1))
    return 名字


def _模板缺失项(模板文本: str) -> list[str]:
    """返回模型里有、模板里**没有**的变量名。"""
    模型变量 = set(_模型变量名().values())
    return sorted(模型变量 - _模板赋值(模板文本))


def _全部机密字段名() -> list[str]:
    """列出模型里**全部**机密字段（按类型判定，不靠任何清单）。"""
    return [
        字段名
        for 字段名 in Settings.model_fields
        if is_secret_field(字段名, Settings)
    ]


# --------------------------------------------------------------------------------------
# 模板 ↔ 模型 一一对应
# --------------------------------------------------------------------------------------


def test_每个配置字段都在模板中有对应赋值() -> None:
    """新增配置项忘了更新模板 → 本用例失败（验收项 A17）。"""
    模板文本 = 应用模板路径.read_text(encoding="utf-8")

    assert _模板缺失项(模板文本) == []


def test_模板里没有模型中不存在的变量() -> None:
    """**双向**可对照 —— 模板残留已删除的变量同样要暴露。"""
    模板文本 = 应用模板路径.read_text(encoding="utf-8")

    多余 = sorted(_模板赋值(模板文本) - set(_模型变量名().values()))

    assert 多余 == []


def test_守护对漏改模板确实报错() -> None:
    """**守护有效**（非空断言）—— 人为删掉一条，判定必须报出缺失。

    没有这一条，「每个字段都在模板里」可能只是**碰巧**通过的空断言。
    """
    模板文本 = 应用模板路径.read_text(encoding="utf-8")
    删掉后 = 模板文本.replace("EA_REDIS_HEALTH_CHECK_INTERVAL=30\n", "")

    assert 删掉后 != 模板文本, "样例变量名必须真实存在于模板中"
    assert _模板缺失项(删掉后) == ["EA_REDIS_HEALTH_CHECK_INTERVAL"]


def test_变量名两两不同且形态合法() -> None:
    """命名规范：``EA_`` 前缀 + 全大写下划线 + 与字段名一一对应（验收项 A2）。"""
    变量名集合 = list(_模型变量名().values())

    assert len(set(变量名集合)) == len(变量名集合), "变量名重复"

    for 字段名, 变量名 in _模型变量名().items():
        assert re.fullmatch(r"EA_[A-Z0-9_]+", 变量名), f"形态不合法: {变量名}"
        assert 变量名 == f"EA_{字段名.upper()}", f"与字段名不对应: {字段名}"


def _模板生效赋值(模板文本: str) -> dict[str, str]:
    """取模板里**未被注释**的赋值行 —— 变量名 → 原始值。

    **只取生效行**：``# EA_XXX=...`` 是「可选配置项」的说明，
    它的值不参与「模板取值 == 模型默认值」的判定。
    """
    赋值: dict[str, str] = {}
    for 行 in 模板文本.splitlines():
        文本 = 行.strip()
        if not 文本 or 文本.startswith("#"):
            continue
        匹配 = _赋值行.match(文本)
        if 匹配:
            赋值[匹配.group(1)] = 文本.split("=", 1)[1].strip()
    return 赋值


def test_模板取值与模型默认值一致(monkeypatch: pytest.MonkeyPatch) -> None:
    """模板里**生效**的取值必须与模型默认值一致。

    **为什么**：模板是「照抄就能跑」的那份配置 —— 它的取值一旦与模型
    默认值分叉，就会出现「按模板部署的行为 ≠ 按默认值行为」，
    而这类分叉**没有任何报错**（两边都合法），只能靠人眼发现。
    """
    模板文本 = 应用模板路径.read_text(encoding="utf-8")
    赋值 = _模板生效赋值(模板文本)
    assert 赋值, "模板必须含生效赋值 —— 否则本用例是空断言"

    全部变量 = list(_模型变量名().values())
    with monkeypatch.context() as 上下文:
        for 变量名 in 全部变量:
            上下文.delenv(变量名, raising=False)
        默认配置 = Settings()

        for 变量名, 原始值 in 赋值.items():
            字段名 = 变量名.removeprefix("EA_").lower()
            assert 字段名 in Settings.model_fields, f"模板变量 {变量名} 无对应字段"

            with monkeypatch.context() as 单项:
                单项.setenv(变量名, 原始值)
                配置 = Settings()

            assert getattr(配置, 字段名) == getattr(默认配置, 字段名), (
                f"{变量名} 的模板取值与模型默认值不一致"
            )


def test_模板定位不依赖当前工作目录(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模板以**仓库根**为锚点 —— 换工作目录仍指向同一份模板。"""
    monkeypatch.chdir(tmp_path)

    assert 应用模板路径.is_file()
    assert _模板缺失项(应用模板路径.read_text(encoding="utf-8")) == []


# --------------------------------------------------------------------------------------
# 机密字段逐个断言：三种形态均无明文
# --------------------------------------------------------------------------------------


#: 各机密字段的**合法**取值样本 —— 明文口令统一用这个标记串。
_机密明文 = "绝密口令"

_机密字段样本: dict[str, str] = {
    "database_url": f"postgresql://tester:{_机密明文}@127.0.0.1:5432/db",
    "redis_url": f"redis://:{_机密明文}@127.0.0.1:6379/0",
    # Phase 2.0b 切片 B · ADR-0034 D4 —— RabbitMQ 连接串。
    "rabbitmq_url": f"amqp://tester:{_机密明文}@127.0.0.1:5672/",
    # Phase 1.0 · ADR-0026 D7 —— 模型 API Key。
    # 该字段**没有格式校验**（它只是不透明字符串），因此没有「非法样本」。
    "model_api_key": _机密明文,
    # Phase 1.1 · ADR-0037 D5 —— 令牌签名密钥（同样是不透明字符串）。
    "auth_token_secret": _机密明文,
}

#: 各机密字段的**非法**取值样本 —— 用于触发该字段自身的校验失败路径。
#:
#: **只覆盖有格式校验的字段** —— 没有校验的字段（如 ``model_api_key``）
#: 无法用自己的取值触发失败，那条路径由下面的「构造失败」用例统一覆盖。
_机密字段非法样本: dict[str, str] = {
    "database_url": f"mysql://tester:{_机密明文}@127.0.0.1:3306/db",
    "redis_url": f"http://tester:{_机密明文}@127.0.0.1:6379/0",
    "rabbitmq_url": f"http://tester:{_机密明文}@127.0.0.1:5672/",
}


@pytest.mark.parametrize("字段名", _全部机密字段名())
def test_机密字段的三种形态均无明文(字段名: str) -> None:
    """**逐个**机密字段断言：可打印视图 / 对象 repr / 校验异常。

    三种形态是日志与错误上报实际会用到的形态 —— 只断言一种会漏掉
    真正的泄露点（``CLAUDE.md`` §4 红线 11 / 14）。
    """
    样本 = _机密字段样本.get(字段名)
    assert 样本 is not None, (
        f"机密字段 {字段名} 缺少测试样本 —— 新增机密字段需纳入本守护"
    )

    配置 = Settings(**cast(Any, {字段名: 样本}))

    # ① 可打印视图
    视图 = 配置.redacted()
    assert 视图[字段名] != 样本
    assert _机密明文 not in str(视图)

    # ② 对象 repr
    assert _机密明文 not in repr(配置)

    # ③ 校验异常（文本 / 明细 / 序列化）
    #
    # **构造必然失败**：production 环境下「CORS 通配来源 + 携带凭据」被
    # 模型级规则拒绝 —— 那条路径的 ``input`` 是**整份输入字典**
    # （含本字段的明文），正是最容易泄露的地方。
    #
    # 用这条规则而不用「缺数据库连接串」：后者在本字段就是 ``database_url``
    # 时**不会**触发 —— 那样构造会成功，用例就变成空断言。
    with pytest.raises(ValidationError) as 异常:
        Settings(
            environment="production",
            cors_origins=["*"],
            cors_allow_credentials=True,
            **cast(Any, {字段名: 样本}),
        )

    assert _机密明文 not in str(异常.value)
    assert _机密明文 not in 异常.value.json()
    assert all(_机密明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())


@pytest.mark.parametrize("字段名", sorted(_机密字段非法样本))
def test_机密字段的自身校验失败路径亦无明文(字段名: str) -> None:
    """该字段**自身**校验失败时，异常形态里同样不含明文。"""
    非法样本 = _机密字段非法样本[字段名]

    with pytest.raises(ValidationError) as 异常:
        Settings(**cast(Any, {字段名: 非法样本}))

    assert _机密明文 not in str(异常.value)
    assert _机密明文 not in 异常.value.json()
    assert all(_机密明文 not in str(错误.get("input", "")) for 错误 in 异常.value.errors())


def test_机密字段判定不依赖任何登记清单() -> None:
    """类型即声明 —— 机密判定不得回退到「手工登记」。"""
    机密字段 = _全部机密字段名()

    assert 机密字段, "模型里必须有机密字段"
    assert set(机密字段) <= set(Settings.model_fields)


# --------------------------------------------------------------------------------------
# 加载与优先级
# --------------------------------------------------------------------------------------


def test_默认值加载() -> None:
    """不提供任何配置时，全部取默认值。"""
    配置 = Settings()

    assert 配置.environment.value == "development"
    assert 配置.port == 8000
    assert 配置.log_level == "INFO"
    assert 配置.allow_remote_hosts == []


def test_环境变量覆盖(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EA_PORT", "9101")
    monkeypatch.setenv("EA_LOG_LEVEL", "DEBUG")

    配置 = Settings()

    assert 配置.port == 9101
    assert 配置.log_level == "DEBUG"


def test_构造参数覆盖环境变量(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EA_PORT", "9101")

    配置 = Settings(port=1234)

    assert 配置.port == 1234


def test_空串视为未设置(monkeypatch: pytest.MonkeyPatch) -> None:
    """``EA_PORT=`` 之类表示「不指定」—— 不报错，取默认值。"""
    monkeypatch.setenv("EA_PORT", "")
    monkeypatch.setenv("EA_LOG_JSON", "")
    monkeypatch.setenv("EA_ALLOW_REMOTE_HOSTS", "")

    配置 = Settings()

    assert 配置.port == 8000
    assert 配置.log_json is None
    assert 配置.allow_remote_hosts == []


def test_优先级为构造参数大于环境变量大于默认值(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """三段优先级一次性钉住（验收项 A5）。"""
    monkeypatch.setenv("EA_PORT", "9101")

    assert Settings().port == 9101  # 环境变量 > 默认值
    assert Settings(port=1234).port == 1234  # 构造参数 > 环境变量


def test_工作目录存在环境文件时不读取它(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``.env`` 文件**不会被读取**（ADR-0020 D6 / 验收项 A7）。"""
    环境文件 = tmp_path / ".env"
    环境文件.write_text("EA_PORT=9999\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert Settings().port == 8000


def test_用例之间的配置状态互不污染(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """环境变量不跨用例残留 —— monkeypatch 在用例结束时还原。"""
    monkeypatch.setenv("EA_PORT", "9999")
    assert Settings().port == 9999

    monkeypatch.undo()

    assert Settings().port == 8000


def test_配置模型不加载任何环境文件() -> None:
    """**不引入**按环境加载不同配置文件的能力（规格 D4 / D5）。"""
    assert Settings.model_config.get("env_file") is None
    assert Settings.model_config.get("env_prefix") == "EA_"


def test_机密字段类型为机密类型() -> None:
    """机密字段的声明方式就是**类型** —— 字段注解是唯一的声明位置。"""
    for 字段名 in _全部机密字段名():
        注解 = Settings.model_fields[字段名].annotation
        assert is_secret_annotation(注解), f"{字段名} 不是机密类型"
