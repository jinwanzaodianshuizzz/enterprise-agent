"""架构守卫：驱动直连与层级违规的 **AST 判定**
（Phase 0.5C-01 · EA-05C01-T09 · Issue #25）。

把两条红线变成 CI 可判定的自动化守卫：

1. **业务包不得直接 import 底层存储驱动**
   （``runtime/**`` / ``application/**`` / ``harness/**`` 不得 import
   ``psycopg`` / ``psycopg2`` / ``asyncpg``）；
2. **基础设施层不得反向依赖业务层**
   （``infrastructure/**`` 不得 import ``application`` / ``runtime`` / ``harness``）。

另附三条同源规则：源码中不得出现 ``create_all`` / ``drop_all``；
依赖声明中不得出现 Alembic；动态导入必须**显式登记**。

**第五条规则（SDK 归属唯一）**：由 :data:`SDK归属表` **数据驱动** ——
每个第三方 SDK 顶层包名登记**唯一合法归属路径**；**未登记**的第三方
SDK 导入同样判失败（「先用再说」不构成放行）。
覆盖**全部**被扫描位置（业务包 / ``shared/`` / 其它基础设施子包 / 组合层 ``apps/``）。
规则一只覆盖业务包，而 ``shared/``
与 ``apps/`` 同样能自建裸 ``ConnectionPool`` 绕过
:class:`~enterprise_agent.infrastructure.redis.client.RedactedConnectionPool`
的 ``repr`` 脱敏 —— 明文口令进日志（``CLAUDE.md`` §4 红线 11 / 14）。

**为什么用 AST 而不是文本 grep**：文本扫描会命中注释与文档字符串 ——
本仓库的注释全是中文，经常正当地提到 ``psycopg`` / ``create_all``
（例如基础设施层 docstring 里解释「为什么不用 create_all」）。
文本扫描会把这些说明判成违规，守卫就会被绕开或被人为放宽。

**为什么不误伤 SQLAlchemy**：CLAUDE.md §2 已把 **ORM = SQLAlchemy Async**
列为已确定技术栈 —— ORM 是工程内的一等公民，不是被封装的外部 SDK。
因此业务包 import ``sqlalchemy`` 是**合规**的（Spec D10）——
它在归属表里登记为「通用库」，允许出现在任何位置。

**``TYPE_CHECKING`` 块中的 import 同样计入**：那只是把违规推迟到类型检查期，
运行时一样会被执行。

**第八条规则（连接池参数不得硬编码）**：连接池大小、溢出上限、等待超时等
参数**只允许**来自进程配置 —— 出现字面量即判失败。
池参数一旦写死在代码里，就出现了**第二个配置来源**（与规则七同源的问题）：
改配置不生效、且不同部署形态被迫共用同一个池。

**第六条规则（``shared/`` 不得越层依赖）**：``shared/`` 是分层图上**最底层**的
通用基础类型层 —— 它不得 import ``application`` / ``runtime`` / ``harness`` /
``infrastructure`` 中的任何一层（规格 D7）。本阶段的请求上下文载体
（``shared/request_context.py``）与异常日志标记原语
（``shared/exceptions/logging_markers.py``）都是「被接入层写、被基础设施层读」
的跨层件，**靠 ``shared/`` 位于所有层之下才成立** —— 一旦反向依赖，
基础设施层就会经由 ``shared/`` 反向依赖接入层。

**第七条规则（禁止直读环境变量）**：除 ``infrastructure/config/`` 外，
任何模块都**不得**出现 ``os.environ`` / ``os.getenv`` / ``environ[...]``
（Phase 0.5F-01 · EA-05F01-T06 · Issue #60）。配置入口必须唯一 ——
业务模块自行读环境变量等于长出**第二个配置来源**，该项配置的覆盖优先级、
脱敏口径与校验时机都会与 ``Settings`` 分道扬镳（规格 D7(4) / 验收项 A1）。

本模块只做判定，不修改源码。
"""

from __future__ import annotations

import ast
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest

from enterprise_agent.infrastructure.future_contracts import FUTURE_RESOURCE_CONTRACTS

pytestmark = pytest.mark.unit

#: 业务层包名（相对 ``src/enterprise_agent/`` 的一级子包）。
业务包 = ("runtime", "application", "harness")

#: 底层存储驱动 —— 业务包**不得**直接 import。
#:
#: **按顶层包名前缀匹配**（Spec D9）：``import psycopg`` / ``import psycopg2``
#: / ``import asyncpg`` 一律命中 —— 判定只看 import 语句的
#: **模块路径**，与被导入的具体名字无关。
#:
#: **Redis SDK 不在此列**：它的归属约束更强（唯一归属，见
#: :data:`SDK归属表` 与规则五），由规则五统一管 —— 否则同一次违规
#: 会被两条规则各报一次，噪音淹没真问题。
禁用驱动 = frozenset({"psycopg", "psycopg2", "asyncpg"})

@dataclass(frozen=True)
class SDK归属:
    """一条 **SDK 归属记录**（规则五的表结构）。

    * ``SDK`` —— 第三方 SDK 的**顶层包名**（判定只看它，与被导入的
      具体名字无关）。
    * ``归属路径段`` —— **唯一合法归属**的包路径段；``None`` 表示
      **通用库**，允许出现在任何位置（但仍须**登记**）。
    * ``已落地`` —— 依赖**尚未落地**的预留条目：``False`` 时
      **不参与越界判定**（依赖都还没装，自然不会有人 import 它 ——
      不误报），但**仍算已登记**。
    """

    SDK: str
    归属路径段: tuple[str, ...] | None = None
    已落地: bool = True


#: **SDK 归属表** —— 第三方 SDK 顶层包名 → 唯一合法归属。
#:
#: **数据驱动**：新增基础设施时**必须先在表中登记**；未登记的第三方
#: SDK 导入一律判失败（规则五的第二段判定）。
#:
#: * **受限 SDK**（``归属路径段`` 非空）—— 只能出现在登记的路径下。
#:   Redis SDK 只能落在 ``infrastructure/redis/``（ADR-0024 D5-5）：
#:   别处自建裸 ``ConnectionPool`` 会绕过 ``repr`` 脱敏，
#:   明文口令进日志（``CLAUDE.md`` §4 红线 11 / 14）。
#: * **通用库**（``归属路径段`` 为 ``None``）—— 允许出现在任何位置，
#:   但必须登记 —— 登记本身就是一次「这个依赖确实是我们要的」的评审。
#: * **预留条目**（``已落地=False``）—— 依赖尚未落地，不参与越界判定。
SDK归属表: dict[str, SDK归属] = {
    # —— 受限 SDK：唯一合法归属 ——
    "redis": SDK归属("redis", ("infrastructure", "redis")),
    "psycopg": SDK归属("psycopg", ("infrastructure", "database")),
    "psycopg2": SDK归属("psycopg2", ("infrastructure", "database")),
    "asyncpg": SDK归属("asyncpg", ("infrastructure", "database")),
    # —— 通用第三方库：允许任意位置，但必须登记 ——
    "fastapi": SDK归属("fastapi"),
    "starlette": SDK归属("starlette"),
    "pydantic": SDK归属("pydantic"),
    "pydantic_core": SDK归属("pydantic_core"),
    "pydantic_settings": SDK归属("pydantic_settings"),
    "sqlalchemy": SDK归属("sqlalchemy"),
    "uvicorn": SDK归属("uvicorn"),
    "uuid6": SDK归属("uuid6"),
    # —— Phase 1.0 · ADR-0026 D3：新引入的通用第三方库 ——
    #
    # **登记为通用库（无唯一归属路径）** —— 图框架与 HTTP 客户端不具备
    # 「底层存储驱动」那种「绕过脱敏连接池」的风险：它们的类型
    # （``StateGraph`` / ``add_messages`` reducer / ``AsyncClient``）
    # 天然跨 ``harness/state`` / ``harness/graph`` / ``integration/llm`` 使用，
    # 强限唯一路径只会逼出无谓的转换层 —— 与 ``fastapi`` / ``sqlalchemy``
    # 的既有处理一致。
    "langgraph": SDK归属("langgraph"),
    "langchain_core": SDK归属("langchain_core"),
    "httpx": SDK归属("httpx"),
    # —— Phase 2.0c 切片 C · ADR-0042 D11：Checkpointer 的连接池 ——
    #
    # ``psycopg_pool`` 是 ``langgraph-checkpoint-postgres`` 的依赖，
    # 本仓库**直接 import** 它来建池（上游的 ``from_conn_string``
    # 只给单连接，不给池）。
    #
    # **归属与 ``psycopg`` 同一条** —— 它同样是「能绕过脱敏连接池」的
    # 底层驱动族，放任它出现在业务包里就等于给规则一开后门。
    "psycopg_pool": SDK归属("psycopg_pool", ("infrastructure", "database")),
}

# —— 预留条目（依赖尚未落地）：**由未来资源接入契约派生** ——
#
# **单一来源**：预留条目不在这张表里手写，而是从
# :data:`~enterprise_agent.infrastructure.future_contracts.FUTURE_RESOURCE_CONTRACTS`
# 派生 —— 契约是「将来接入时必须满足什么」的唯一评审点，
# 两处各写一份必然漂移（契约改了归属路径，守卫表却没改）。
#
# 依赖尚未落地 → ``已落地=False`` → 不参与越界判定，也不算「未登记」；
# 依赖已落地（``sdk_landed=True``）→ **受限条目** → import 只允许出现在
# 契约登记的归属路径下（Phase 2.0b 切片 B：``aio_pika`` 落地）。
for _契约 in FUTURE_RESOURCE_CONTRACTS.values():
    SDK归属表[_契约.sdk] = SDK归属(_契约.sdk, _契约.owner_path, 已落地=_契约.sdk_landed)

#: 工程**内部**的顶层包名 —— 不属于第三方 SDK。
内部顶层包 = frozenset({"enterprise_agent", "apps"})

#: 基础设施层**不得**反向依赖的业务层包名。
业务层包名 = frozenset({"application", "runtime", "harness"})

#: ``shared/`` **不得**依赖的上层包名（规则六）。
#:
#: ``shared/`` 是分层图上**最底层**的通用基础类型层（规格 D7）——
#: 任何对具体层的依赖都是**越层**（向上）。``application`` / ``infrastructure``
#: 是规格点名的两个反例；``runtime`` / ``harness`` 同理。
上层包名 = frozenset({"application", "runtime", "harness", "infrastructure"})

#: 源码根目录（业务包 / 基础设施层）。
源码根 = Path(__file__).resolve().parents[2] / "src" / "enterprise_agent"

#: 组合层目录（进程入口）。
组合层根 = Path(__file__).resolve().parents[2] / "apps"

#: 动态导入**显式登记白名单**：``相对路径 → 允许动态导入的模块名集合``。
#:
#: **登记 = 可评审**：条目必须逐条写出来、说明理由。
#: 「扫不到就算过」不构成放行 —— 未登记的动态导入一律判违规。
#:
#: 当前为空：源码中**没有**任何动态导入。将来出现时必须在此登记。
动态导入白名单: dict[str, frozenset[str]] = {}


@dataclass(frozen=True)
class 导入记录:
    """一条 import 语句。"""

    模块: str
    行号: int
    类型检查期: bool
    #: 相对导入的层级数（``from .x`` 为 1、``from ..x`` 为 2……）；
    #: **绝对导入为 0**。用于把相对导入解析回它真正指向的包。
    相对层级: int = 0


@dataclass(frozen=True)
class 违规记录:
    """一条架构违规。"""

    规则: str
    位置: str
    说明: str


def _解析(源码: str) -> ast.Module:
    """把源码解析成 AST。"""
    return ast.parse(源码)


def _是类型检查判断(节点: ast.expr) -> bool:
    """判断一个表达式是否为 ``TYPE_CHECKING``。

    覆盖两种写法：``if TYPE_CHECKING:`` 与 ``if typing.TYPE_CHECKING:``。
    """
    return (
        isinstance(节点, ast.Name) and 节点.id == "TYPE_CHECKING"
    ) or (
        isinstance(节点, ast.Attribute) and 节点.attr == "TYPE_CHECKING"
    )


def _遍历导入(
    节点: ast.AST, 类型检查期: bool, 记录: list[导入记录]
) -> None:
    """递归遍历 AST，收集 import 并标记是否位于 ``TYPE_CHECKING`` 块内。

    **必须携带「当前处于类型检查块」的状态向下传递** ——
    ``ast.walk`` 只遍历**后代**、不返回祖先，无法回答
    「这个 import 是不是在 ``if TYPE_CHECKING:`` 里」。
    """
    if isinstance(节点, ast.If) and _是类型检查判断(节点.test):
        # 该 if 的 body 处于类型检查期；orelse 不算（``else`` 分支是运行期路径）
        for 子 in 节点.body:
            _遍历导入(子, True, 记录)
        for 子 in 节点.orelse:
            _遍历导入(子, 类型检查期, 记录)
        return

    if isinstance(节点, ast.Import):
        for 别名 in 节点.names:
            记录.append(
                导入记录(
                    模块=别名.name,
                    行号=节点.lineno,
                    类型检查期=类型检查期,
                )
            )
        return

    if isinstance(节点, ast.ImportFrom):
        模块 = 节点.module or ""
        if 节点.level > 0:
            # 相对导入：``..x`` 的目标按层级上跳拼接（够用即可，
            # 判定只关心「是否指向业务层包」）。
            模块 = "." * 节点.level + 模块
        for _别名 in 节点.names:
            记录.append(
                导入记录(
                    模块=模块,
                    行号=节点.lineno,
                    类型检查期=类型检查期,
                    相对层级=节点.level,
                )
            )
        return

    for 子节点 in ast.iter_child_nodes(节点):
        _遍历导入(子节点, 类型检查期, 记录)


def 收集导入(源码: str) -> list[导入记录]:
    """收集源码中的全部 import。

    含 ``TYPE_CHECKING`` 块内的 import，并**标记**它们。
    """
    记录: list[导入记录] = []
    _遍历导入(_解析(源码), False, 记录)
    return 记录


def 顶层模块(模块: str) -> str:
    """取模块路径的第一段。"""
    return 模块.lstrip(".").split(".", 1)[0]


def 查SDK归属(模块: str) -> SDK归属 | None:
    """按**完整模块路径**查出归属条目 —— **最长前缀优先**。

    **为什么不能只看顶层包名** —— 归属表的键**可以是带点的模块路径**
    （如 ``langgraph.checkpoint.postgres``：发行名是
    ``langgraph-checkpoint-postgres``，但上游把实现包装在
    ``langgraph.checkpoint.postgres`` 下 —— 源码里 import 的是后者）。
    只按顶层包名匹配的话，``langgraph.checkpoint.postgres`` 会被
    ``langgraph`` 那条「通用库」条目吃掉，**登记的归属路径形同虚设**。

    **最长前缀优先** —— ``langgraph.checkpoint.postgres.aio`` 同时命中
    ``langgraph`` 与 ``langgraph.checkpoint.postgres``；**更具体的赢**。
    反过来 ``langgraph.checkpoint.base``（Checkpointer 的**基类**，
    不含具体实现）只命中 ``langgraph`` —— 不受 Checkpointer 的归属限制。

    :param 模块: import 语句的模块路径（可能带相对导入前缀）。
    :return: 命中的归属条目；未命中返回 ``None``。
    """
    路径 = 模块.lstrip(".")
    命中: SDK归属 | None = None
    命中长度 = -1
    for 名字, 条目 in SDK归属表.items():
        if (路径 == 名字 or 路径.startswith(f"{名字}.")) and len(名字) > 命中长度:
            命中, 命中长度 = 条目, len(名字)
    return 命中


def 所属包(路径: Path) -> str | None:
    """取路径所属的**一级包名**。

    以 ``enterprise_agent`` 目录为界：``src/enterprise_agent/runtime/x.py``
    → ``runtime``。取**第一个** ``enterprise_agent`` 目录，避免
    ``tests/.../enterprise_agent/...`` 之类的路径误判。
    """
    段 = 路径.parts
    for 序 in range(len(段) - 1):
        if 段[序] == "enterprise_agent":
            return 段[序 + 1]
    return None


def 是业务包文件(路径: Path) -> bool:
    """判断文件是否位于业务包（``runtime`` / ``application`` / ``harness``）下。"""
    return 所属包(路径) in 业务包


def 是基础设施文件(路径: Path) -> bool:
    """判断文件是否位于 ``infrastructure/`` 下。"""
    return 所属包(路径) == "infrastructure"


def 归属路径段(路径: Path) -> tuple[str, ...]:
    """取路径相对 ``enterprise_agent/`` 的**包路径段**。

    ``src/enterprise_agent/infrastructure/redis/client.py``
    → ``("infrastructure", "redis")``。

    组合层（``apps/``）没有 ``enterprise_agent`` 段 —— 返回空元组，
    表示「不在 ``enterprise_agent`` 包内」，从而**不**落在任何
    基础设施归属里。
    """
    段 = 路径.parts
    for 序 in range(len(段) - 1):
        if 段[序] == "enterprise_agent":
            return tuple(段[序 + 1 : -1])
    return ()


def 规则一_业务包不得直连驱动(路径: Path, 源码: str) -> list[违规记录]:
    """业务包不得 import ``psycopg`` / ``psycopg2`` / ``asyncpg``。"""
    if not 是业务包文件(路径):
        return []
    违规: list[违规记录] = []
    for 记录 in 收集导入(源码):
        if 顶层模块(记录.模块) in 禁用驱动:
            违规.append(
                违规记录(
                    规则="业务包驱动直连",
                    位置=f"{路径}:{记录.行号}",
                    说明=f"业务包不得直接 import {记录.模块}（须走基础设施层）",
                )
            )
    return 违规


def _是第三方导入(记录: 导入记录) -> bool:
    """判断一条 import 是否指向**第三方**（非标准库、非工程内部）。

    * **相对导入** → 工程内部，不算第三方；
    * **工程内部顶层包**（``enterprise_agent`` / ``apps``）→ 不算；
    * **标准库**（``sys.stdlib_module_names``）→ 不算；
    * 其余 → 第三方。
    """
    if 记录.相对层级 > 0:
        return False
    顶层 = 顶层模块(记录.模块)
    if not 顶层:
        return False
    if 顶层 in 内部顶层包:
        return False
    return 顶层 not in sys.stdlib_module_names


def 规则五_SDK归属唯一(路径: Path, 源码: str) -> list[违规记录]:
    """受限 SDK 的 import **只允许**出现在登记的归属路径下。

    **判定口径**：import 的**顶层包名**命中归属表且该条目**受限**
    （``归属路径段`` 非空）即判定 —— 与被导入的具体名字无关
    （``import redis`` / ``import redis.asyncio`` /
    ``from redis.asyncio import Redis`` 一律算）。

    **为什么需要这条独立规则**：规则一只覆盖业务包（``runtime`` /
    ``application`` / ``harness``），而 ``shared/``、``apps/``（组合层）
    与其它基础设施子包都不在其内 —— 它们同样可以 ``import redis``
    自建裸 ``ConnectionPool``，从而绕过
    :class:`~enterprise_agent.infrastructure.redis.client.RedactedConnectionPool`
    的 ``repr`` 脱敏：一次 ``logger.debug("pool=%s", pool)`` 就把明文口令
    写进日志（``CLAUDE.md`` §4 红线 11 / 14）。

    **不与规则一重复报告**：``psycopg`` 一类底层驱动在业务包中的越界
    已由规则一报告 —— 同一次违规被两条规则各报一次，噪音淹没真问题。
    规则一**不覆盖**的位置（``shared/`` / 组合层 / 其它基础设施子包）
    则由本规则报出 —— 那是规则一的缺口，不是重复。
    """
    违规: list[违规记录] = []
    for 记录 in 收集导入(源码):
        条目 = 查SDK归属(记录.模块)
        if 条目 is None or 条目.归属路径段 is None or not 条目.已落地:
            continue
        if 归属路径段(路径)[: len(条目.归属路径段)] == 条目.归属路径段:
            continue
        顶层 = 顶层模块(记录.模块)
        if 顶层 in 禁用驱动 and 是业务包文件(路径):
            continue  # 规则一已报
        违规.append(
            违规记录(
                规则="SDK 归属越界",
                位置=f"{路径}:{记录.行号}",
                说明=(
                    f"{顶层} SDK 的 import 只允许出现在 "
                    f"{'/'.join(条目.归属路径段)}/ 下 —— 此处 import {记录.模块}"
                ),
            )
        )
    return 违规


def 规则五_未登记第三方SDK(路径: Path, 源码: str) -> list[违规记录]:
    """**未登记**的第三方 SDK 导入一律判失败。

    **为什么**：归属表是「这个依赖我们确实要用」的**唯一评审点**。
    未登记就用，等于绕过评审 —— 「先用再说」在本仓库不成立。
    """
    违规: list[违规记录] = []
    for 记录 in 收集导入(源码):
        if not _是第三方导入(记录):
            continue
        if 查SDK归属(记录.模块) is not None:
            continue
        顶层 = 顶层模块(记录.模块)
        违规.append(
            违规记录(
                规则="第三方 SDK 未登记",
                位置=f"{路径}:{记录.行号}",
                说明=(
                    f"第三方 SDK {顶层} 未在 SDK 归属表中登记 —— "
                    "新增依赖必须先登记归属（受限 SDK 还要登记唯一合法路径）"
                ),
            )
        )
    return 违规


def 规则二_基础设施不得反向依赖业务层(路径: Path, 源码: str) -> list[违规记录]:
    """``infrastructure/**`` 不得 import 任何业务层模块。"""
    if not 是基础设施文件(路径):
        return []
    违规: list[违规记录] = []
    for 记录 in 收集导入(源码):
        if not 记录.模块.startswith("enterprise_agent."):
            continue
        段 = 记录.模块.split(".")
        if len(段) > 1 and 段[1] in 业务层包名:
            违规.append(
                违规记录(
                    规则="基础设施反向依赖业务层",
                    位置=f"{路径}:{记录.行号}",
                    说明=f"infrastructure 不得 import {记录.模块}",
                )
            )
    return 违规


def _导入目标一级包(路径: Path, 记录: 导入记录) -> str | None:
    """解析一条 import 的目标落在 ``enterprise_agent`` 之下的**哪一级包**。

    返回一级包名（如 ``application``）；目标不在 ``enterprise_agent`` 包内
    （标准库 / 第三方）或无法解析时返回 ``None``。

    **相对导入也要解析**：``from ...application.api import x`` 指向的是
    接入层，但模块路径字符串里只有点号 —— 不解析就会漏判。
    """
    if 记录.相对层级 == 0:
        段 = 记录.模块.split(".")
        if len(段) < 2 or 段[0] != "enterprise_agent":
            return None
        return 段[1]

    # 相对导入：以「文件所在包」为起点按层级上跳。
    所在包 = 归属路径段(路径)  # 例如 ("shared", "exceptions")
    上跳 = 记录.相对层级 - 1
    基准 = 所在包[: len(所在包) - 上跳] if 上跳 < len(所在包) else ()
    目标段 = tuple(段 for 段 in 记录.模块.split(".") if 段)
    if not 目标段:
        return None
    全段 = 基准 + 目标段
    if 全段 and 全段[0] == "enterprise_agent":
        全段 = 全段[1:]
    return 全段[0] if 全段 else None


def 规则六_shared不得越层依赖(路径: Path, 源码: str) -> list[违规记录]:
    """``shared/`` 不得 import 任何**上层**包（规格 D7）。

    **为什么需要这条规则**：``shared/`` 是**最底层**的通用基础类型层。
    本阶段的两个跨层件 —— ``shared/request_context.py``（被接入层写、
    被基础设施层读）与 ``shared/exceptions/logging_markers.py``（异常
    「已记录」标记）—— 正是靠 ``shared/`` 位于所有层**之下**才成立的。
    一旦 ``shared/`` import ``application/``，基础设施层就会经由 ``shared/``
    反向依赖接入层，依赖方向被反转。

    **判定口径**：目标落在 ``enterprise_agent`` 之下的
    :data:`上层包名` 即违规；``shared/`` 内部互引、标准库与第三方**不违规**。
    相对导入按其**真实目标**判定。
    """
    if 所属包(路径) != "shared":
        return []
    违规: list[违规记录] = []
    for 记录 in 收集导入(源码):
        目标 = _导入目标一级包(路径, 记录)
        if 目标 is None or 目标 not in 上层包名:
            continue
        违规.append(
            违规记录(
                规则="shared 越层依赖",
                位置=f"{路径}:{记录.行号}",
                说明=(
                    f"shared/ 是最底层，不得依赖上层包 {目标}"
                    f"（此处 import {记录.模块}）—— 跨层通用件必须留在 shared/"
                ),
            )
        )
    return 违规


def 规则三_禁止create_all与drop_all(源码: str, 位置: str) -> list[违规记录]:
    """源码中不得出现 ``create_all`` / ``drop_all`` 调用。

    表结构变更的唯一路径是**版本化 SQL 脚本**（CLAUDE.md §6.2）；
    ``create_all`` 会在生产环境静默改表。
    """
    违规: list[违规记录] = []
    for 节点 in ast.walk(_解析(源码)):
        if not isinstance(节点, ast.Call):
            continue
        函数 = 节点.func
        名字 = None
        if isinstance(函数, ast.Attribute):
            名字 = 函数.attr
        elif isinstance(函数, ast.Name):
            名字 = 函数.id
        if 名字 in {"create_all", "drop_all"}:
            违规.append(
                违规记录(
                    规则="禁止 create_all / drop_all",
                    位置=f"{位置}:{节点.lineno}",
                    说明=f"不得调用 {名字}() —— 表结构变更走版本化 SQL 脚本",
                )
            )
    return 违规


def _动态导入绑定(源码: str) -> tuple[set[str], set[str]]:
    """收集源码里**绑定了导入函数**的名字。

    返回 ``(importlib 模块别名集合, 导入函数名别名集合)``。

    **为什么要收集别名**：只认 ``importlib.import_module(...)`` 会漏掉
    ``from importlib import import_module`` 之后的 ``import_module(...)``，
    以及 ``import importlib as il`` 之后的 ``il.import_module(...)`` ——
    绕过方式都是同一个：**换个名字再调**。
    """
    模块别名: set[str] = set()
    函数别名: set[str] = {"__import__"}  # 内建的 ``__import__`` 恒为动态导入
    for 节点 in ast.walk(_解析(源码)):
        if isinstance(节点, ast.Import):
            for 别名 in 节点.names:
                if 别名.name == "importlib":
                    模块别名.add(别名.asname or "importlib")
                elif 别名.name == "__import__":
                    函数别名.add(别名.asname or "__import__")
        elif isinstance(节点, ast.ImportFrom):
            if 节点.module != "importlib":
                continue
            for 别名 in 节点.names:
                if 别名.name in {"import_module", "__import__"}:
                    函数别名.add(别名.asname or 别名.name)
    return 模块别名, 函数别名


def _动态导入目标(
    节点: ast.Call, 模块别名: set[str], 函数别名: set[str]
) -> tuple[bool, str | None]:
    """判定一个调用是否为动态导入，并取出其目标模块名。

    返回 ``(是否为动态导入, 目标模块名)``：

    - 目标为**字面量字符串** → 取其值；
    - 目标**不是字面量** → 目标为 ``None`` —— 意味着**无法登记**，
      调用方必须把它判违规（见 :func:`规则四_动态导入必须显式登记`）。
    """
    函数 = 节点.func
    是导入调用 = (
        isinstance(函数, ast.Attribute)
        and 函数.attr in {"import_module", "__import__"}
        and isinstance(函数.value, ast.Name)
        and 函数.value.id in 模块别名
    ) or (isinstance(函数, ast.Name) and 函数.id in 函数别名)
    if not 是导入调用:
        return False, None
    if not 节点.args:
        return True, None
    首参 = 节点.args[0]
    if isinstance(首参, ast.Constant) and isinstance(首参.value, str):
        return True, 首参.value
    return True, None


def 收集动态导入(源码: str) -> list[tuple[int, str | None]]:
    """收集源码中的全部动态导入调用 → ``(行号, 目标模块名)``。

    目标为 ``None`` 表示**目标不是字面量**（变量 / 拼接 / 函数调用）。
    """
    模块别名, 函数别名 = _动态导入绑定(源码)
    结果: list[tuple[int, str | None]] = []
    for 节点 in ast.walk(_解析(源码)):
        if not isinstance(节点, ast.Call):
            continue
        是导入, 目标 = _动态导入目标(节点, 模块别名, 函数别名)
        if 是导入:
            结果.append((节点.lineno, 目标))
    return 结果


def 规则四_动态导入必须显式登记(
    路径: Path, 源码: str, 白名单: Mapping[str, frozenset[str]]
) -> list[违规记录]:
    """动态导入必须**显式登记**在白名单里。

    未登记的动态导入一律判违规 —— 「扫不到就算过」不构成放行。

    **目标不是字面量时同样判违规**：目标来自变量 / 拼接 / 函数调用时，
    守卫**无法知道**导入的是什么，也就无从登记 —— 放行等于「扫不到就算过」。
    白名单里登记的是**具体模块名**，登记不了「一个运行时才知道的名字」。
    """
    违规: list[违规记录] = []
    允许 = 白名单.get(_相对键(路径), frozenset())
    for 行号, 目标 in 收集动态导入(源码):
        if 目标 is None:
            违规.append(
                违规记录(
                    规则="动态导入未登记",
                    位置=f"{路径}:{行号}",
                    说明=(
                        "动态导入的目标不是字面量常量 —— 守卫无法判定导入的是什么，"
                        "不得放行（请改为字面量，或改用静态 import）"
                    ),
                )
            )
            continue
        if 目标 not in 允许:
            违规.append(
                违规记录(
                    规则="动态导入未登记",
                    位置=f"{路径}:{行号}",
                    说明=f"动态导入 {目标}() 必须在守卫白名单中显式登记",
                )
            )
    return 违规


def _相对键(路径: Path) -> str:
    """把路径转成相对 ``backend/`` 的键 —— 白名单的索引键。

    不在 ``backend/`` 之下时退回绝对路径（仅临时目录场景）。
    """
    后端根 = Path(__file__).resolve().parents[2]
    try:
        return str(Path(路径).resolve().relative_to(后端根))
    except ValueError:
        return str(Path(路径).resolve())


# --------------------------------------------------------------------------------------
# 规则七：禁止直读环境变量（配置入口唯一）
# --------------------------------------------------------------------------------------

#: **配置读取的唯一合法归属** —— ``infrastructure/config/``。
#:
#: 只有配置模块可以把进程级配置读出来（ADR-0020 D3）；
#: 其它任何模块自行读环境变量，都会长出**第二个配置入口**
#: （规格 D7(4) / 验收项 A1）。
配置模块路径段 = ("infrastructure", "config")


def 是配置模块(路径: Path) -> bool:
    """判断文件是否位于 ``infrastructure/config/`` 下（合法归属）。"""
    return 归属路径段(路径)[: len(配置模块路径段)] == 配置模块路径段


def 是组合层文件(路径: Path) -> bool:
    """判断文件是否位于**组合层**（``backend/apps/``）下。

    组合层没有 ``enterprise_agent`` 段 —— :func:`所属包` 对它返回 ``None``。
    """
    段 = 路径.parts
    if "enterprise_agent" in 段:
        return False
    return "apps" in 段


def _os_模块别名(树: ast.AST) -> set[str]:
    """收集指向 ``os`` 模块的**本地名**。

    ``import os`` → ``{"os"}``；``import os as o`` → ``{"o"}``。
    **别名必须一并识别** —— 否则 ``import os as o`` 就是绕过规则的口子。
    """
    名字: set[str] = set()
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Import):
            for 别名 in 节点.names:
                if 别名.name == "os":
                    名字.add(别名.asname or "os")
    return 名字


def _os_直接导入名(树: ast.AST) -> tuple[set[str], set[str]]:
    """收集 ``from os import ...`` 引入的本地名。

    :return: ``(environ 形态的映射名, getenv 形态的函数名)``。
    """
    映射名: set[str] = set()
    函数名: set[str] = set()
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.ImportFrom) and 节点.module == "os":
            for 别名 in 节点.names:
                本地名 = 别名.asname or 别名.name
                if 别名.name == "environ":
                    映射名.add(本地名)
                elif 别名.name == "getenv":
                    函数名.add(本地名)
    return 映射名, 函数名


def _环境变量读取点(源码: str) -> list[tuple[int, str]]:
    """收集源码里**直读环境变量**的位置。

    覆盖的形态：

    * ``os.environ`` / ``os.environ["X"]`` / ``os.environ.get("X")``；
    * ``os.getenv("X")``；
    * ``environ["X"]`` / ``environ.get("X")``（``from os import environ`` 之后）；
    * ``getenv("X")``（``from os import getenv`` 之后）；
    * ``from os import environ`` / ``from os import getenv`` 本身。

    **按「名字绑定」判定，而不是按字面量** —— ``import os as o`` /
    ``from os import getenv`` 之类的别名与直接导入同样要命中，
    否则换个写法就能绕过规则。

    **用 AST 判定而不是文本扫描** —— 注释与文档字符串里正当地提到
    ``os.environ``（例如解释「为什么不允许直读」）会被误伤。
    """
    命中: list[tuple[int, str]] = []
    树 = _解析(源码)
    os别名 = _os_模块别名(树)
    映射名, 函数名 = _os_直接导入名(树)

    for 节点 in ast.walk(树):
        if isinstance(节点, ast.ImportFrom) and 节点.module == "os":
            for 别名 in 节点.names:
                if 别名.name in {"environ", "getenv"}:
                    命中.append((节点.lineno, f"from os import {别名.name}"))
        elif isinstance(节点, ast.Attribute):
            基础 = 节点.value
            if isinstance(基础, ast.Name):
                if 基础.id in os别名 and 节点.attr in {"environ", "getenv"}:
                    命中.append((节点.lineno, ast.unparse(节点)))
                elif 基础.id in 映射名:
                    # ``environ.get(...)`` / ``environ.setdefault(...)``
                    命中.append((节点.lineno, ast.unparse(节点)))
        elif isinstance(节点, ast.Subscript):
            基础 = 节点.value
            if isinstance(基础, ast.Name) and 基础.id in 映射名:
                命中.append((节点.lineno, ast.unparse(节点)))
        elif isinstance(节点, ast.Call):
            函数 = 节点.func
            if isinstance(函数, ast.Name) and 函数.id in 函数名:
                命中.append((节点.lineno, ast.unparse(节点)))
    return 命中


def 规则七_禁止直读环境变量(路径: Path, 源码: str) -> list[违规记录]:
    """除配置模块外，**不得直读环境变量**。

    **为什么需要这条规则**：配置入口必须唯一（验收项 A1）。业务模块
    自行 ``os.environ`` 读取，等于长出第二个配置来源 —— 该项配置的
    覆盖优先级、脱敏口径、校验时机都会与 ``Settings`` 分道扬镳。
    """
    if 是配置模块(路径):
        return []
    if 所属包(路径) is None and not 是组合层文件(路径):
        return []
    违规: list[违规记录] = []
    for 行号, 片段 in _环境变量读取点(源码):
        违规.append(
            违规记录(
                规则="直读环境变量",
                位置=f"{路径}:{行号}",
                说明=(
                    f"{片段} —— 配置入口必须唯一："
                    "请经 infrastructure/config 的 Settings 获取配置"
                ),
            )
        )
    return 违规


# --------------------------------------------------------------------------------------
# 规则八：连接池参数不得硬编码（Phase 0.6-01 · EA-0601-T06 · Issue #68）
# --------------------------------------------------------------------------------------

#: **连接池参数** —— 只允许来自进程配置。
#:
#: 覆盖 SQLAlchemy（``pool_size`` / ``max_overflow`` / ``pool_timeout`` /
#: ``pool_recycle`` / ``connect_timeout``）与 redis-py（``max_connections`` /
#: ``socket_connect_timeout`` / ``socket_timeout`` / ``health_check_interval``）。
#:
#: **为什么禁**：池参数写死在代码里 = 长出**第二个配置来源**
#: （与规则七同源的问题）—— 改配置不生效，且不同部署形态被迫共用同一个池。
连接池参数 = frozenset(
    {
        "pool_size",
        "max_overflow",
        "pool_timeout",
        "pool_recycle",
        "connect_timeout",
        "max_connections",
        "socket_connect_timeout",
        "socket_timeout",
        "health_check_interval",
        # —— ``psycopg_pool`` 的口径（Phase 2.0c · 切片 C）——
        # Checkpointer 用的是**自己的一套**池（不是 SQLAlchemy 引擎的那个），
        # 它的尺寸参数同样**不得硬编码**。
        "min_size",
        "max_size",
    }
)


def _是数值字面量(节点: ast.expr) -> bool:
    """判断一个节点是否为**数值字面量**。

    **布尔不算数值** —— ``True`` / ``False`` 是 ``bool``，
    而 ``bool`` 是 ``int`` 的子类，不排除就会把开关参数误判成池参数。
    """
    return (
        isinstance(节点, ast.Constant)
        and isinstance(节点.value, (int, float))
        and not isinstance(节点.value, bool)
    )


def 规则八_连接池参数不得硬编码(路径: Path, 源码: str) -> list[违规记录]:
    """连接池参数**只允许**来自进程配置 —— 出现字面量即判失败。

    **判定两种形态**：

    * **关键字实参**：``create_async_engine(url, pool_size=5)``；
    * **字典字面量**：``connect_args={"connect_timeout": 10}``
      （SQLAlchemy 的连接参数走字典，不走关键字）。

    **不误伤配置项的默认值**：``Settings`` 里的
    ``database_pool_size: int = 5`` 是**配置默认值**（合法的单一来源），
    它既不是调用实参也不是字典字面量 —— 判定口径因此不受影响。
    """
    违规: list[违规记录] = []
    树 = _解析(源码)
    for 节点 in ast.walk(树):
        if isinstance(节点, ast.Call):
            for 关键字 in 节点.keywords:
                if 关键字.arg in 连接池参数 and _是数值字面量(关键字.value):
                    违规.append(
                        违规记录(
                            规则="连接池参数硬编码",
                            位置=f"{路径}:{getattr(节点, 'lineno', 0)}",
                            说明=(
                                f"连接池参数 {关键字.arg} 不得写死 —— "
                                "只允许来自进程配置（Settings）"
                            ),
                        )
                    )
        elif isinstance(节点, ast.Dict):
            for 键, 值 in zip(节点.keys, 节点.values, strict=True):
                if (
                    isinstance(键, ast.Constant)
                    and isinstance(键.value, str)
                    and 键.value in 连接池参数
                    and _是数值字面量(值)
                ):
                    违规.append(
                        违规记录(
                            规则="连接池参数硬编码",
                            位置=f"{路径}:{getattr(节点, 'lineno', 0)}",
                            说明=(
                                f"连接池参数 {键.value} 不得写死 —— "
                                "只允许来自进程配置（Settings）"
                            ),
                        )
                    )
    return 违规


# --------------------------------------------------------------------------------------
# 规则九：生产代码的标识符必须用英文（Phase 0.7-01）
# --------------------------------------------------------------------------------------

#: CJK 统一表意文字区 —— 标识符里出现这些字符即判违规。
_CJK起 = "一"
_CJK止 = "鿿"


def _含中文(名字: str) -> bool:
    """标识符里是否含中文字符。"""
    return any(_CJK起 <= 字 <= _CJK止 for 字 in 名字)


def 规则九_生产标识符必须英文(路径: Path, 源码: str) -> list[违规记录]:
    """**生产代码的标识符一律用英文** —— 出现中文标识符即判失败。

    **为什么需要这条规则**（``CLAUDE.md`` / ``pyproject.toml`` 的
    ``per-file-ignores`` 注释）：测试代码统一使用中文标识符（用例名即
    断言意图），**生产代码的标识符一律用英文** —— 生产代码是团队协作
    与外部阅读的界面，混用两套命名会让「哪条约束适用于哪里」失焦。

    **判定范围**：函数名 / 类名 / 参数名 / 赋值目标 / 属性名 / 导入别名。
    **不判定字符串字面量与注释** —— 中文文案、日志文本、文档字符串
    全部合法（这也是为什么用 AST 而不是文本 grep）。
    """
    违规: list[违规记录] = []
    树 = _解析(源码)
    for 节点 in ast.walk(树):
        候选: list[str] = []
        if isinstance(节点, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            候选.append(节点.name)
        elif isinstance(节点, ast.arg):
            候选.append(节点.arg)
        elif isinstance(节点, ast.Name) and isinstance(节点.ctx, ast.Store):
            候选.append(节点.id)
        elif isinstance(节点, ast.Attribute):
            候选.append(节点.attr)
        elif isinstance(节点, ast.alias):
            候选.append(节点.asname or 节点.name.split(".")[0])
        for 名字 in 候选:
            if _含中文(名字):
                违规.append(
                    违规记录(
                        规则="生产标识符含中文",
                        位置=f"{路径}:{getattr(节点, 'lineno', 0)}",
                        说明=f"标识符 {名字!r} 含中文 —— 生产代码标识符一律用英文",
                    )
                )
    return 违规


def 规则十二_runtime不得依赖上层与图框架(路径: Path, 源码: str) -> list[违规记录]:
    """``runtime/`` 下**不得** import ``harness`` 或 ``langgraph``。

    **两条边界**（``CLAUDE.md`` §3 的分层职责）：

    * **不依赖 Harness** —— Runtime 不反向依赖 Harness（§3 / §5.9）；
      Runtime 是**被依赖**的一方（图节点经 Ports 通道调用它）。
    * **不依赖 ``langgraph``** —— Runtime **不参与 LLM 推理逻辑**
      （§3「LangGraph Executor 与 Harness 分离」）。Event Manager 尤其要
      守住这条：它只认**标准** ``AgentEvent``，一旦它认识图框架的事件
      结构，事件持久化就与 Harness 的投影逻辑**耦合**了
      （规格 §5.1「不依赖 LangGraph、不解析 LangGraph 内部事件结构」）。

    **这条规则是票面 T02 4.8 的守卫化** —— 原文是
    「``runtime/event/manager.py`` 零 ``harness`` import、零 ``langgraph``
    import」；写成**层级别**的规则比写成**单文件**的断言更能防住
    「换个文件再犯」。
    """
    违规: list[违规记录] = []
    if 所属包(路径) != "runtime":
        return 违规
    for 记录 in 收集导入(源码):
        名字 = 记录.模块
        命中 = (
            名字.startswith("enterprise_agent.harness")
            or 名字 == "langgraph"
            or 名字.startswith("langgraph.")
        )
        if not 命中:
            continue
        违规.append(
            违规记录(
                规则="Runtime 依赖上层或图框架",
                位置=f"{路径}:{记录.行号}",
                说明=(
                    f"runtime/ 不得 import {名字} —— Runtime 不反向依赖 "
                    "Harness，也不参与 LLM 推理逻辑（CLAUDE.md §3 / §5.9）"
                ),
            )
        )
    return 违规


def 扫描目录(
    根: Path,
    白名单: Mapping[str, frozenset[str]],
    *,
    检查标识符: bool,
) -> list[违规记录]:
    """扫描目录下的全部 ``.py`` 文件，返回全部违规。

    :param 检查标识符: 是否启用**规则九**（生产标识符必须英文）。
        规则九只对**生产代码**成立 —— 测试代码按 ``pyproject.toml``
        的 ``per-file-ignores`` 统一使用中文标识符。

        **这个参数没有默认值 —— 必须显式声明**。给了默认值 ``False``，
        真实源码树哨兵一旦忘记传 ``True``，规则九就**静默失效**，
        而哨兵依然绿灯 —— 守卫失去作用却不留痕迹。
    """
    违规: list[违规记录] = []
    for 路径 in sorted(根.rglob("*.py")):
        源码 = 路径.read_text(encoding="utf-8")
        违规.extend(规则一_业务包不得直连驱动(路径, 源码))
        违规.extend(规则二_基础设施不得反向依赖业务层(路径, 源码))
        违规.extend(规则三_禁止create_all与drop_all(源码, str(路径)))
        违规.extend(规则四_动态导入必须显式登记(路径, 源码, 白名单))
        违规.extend(规则五_SDK归属唯一(路径, 源码))
        违规.extend(规则五_未登记第三方SDK(路径, 源码))
        违规.extend(规则六_shared不得越层依赖(路径, 源码))
        违规.extend(规则七_禁止直读环境变量(路径, 源码))
        违规.extend(规则八_连接池参数不得硬编码(路径, 源码))
        if 检查标识符:
            违规.extend(规则九_生产标识符必须英文(路径, 源码))
        违规.extend(规则十二_runtime不得依赖上层与图框架(路径, 源码))
    return 违规


def _写临时文件(目录: Path, 名称: str, 源码: str) -> Path:
    """写一个临时 ``.py`` 文件并返回其路径。"""
    路径 = 目录 / 名称
    路径.parent.mkdir(parents=True, exist_ok=True)
    路径.write_text(源码, encoding="utf-8")
    return 路径


# --------------------------------------------------------------------------------------
# 规则一：业务包不得直连驱动
# --------------------------------------------------------------------------------------


def test_规则一_业务包import驱动被检出(tmp_path: Path) -> None:
    """反例：业务包 import ``psycopg`` → 检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "bad.py",
        "bad.py",
        "import psycopg\n",
    )

    违规 = 规则一_业务包不得直连驱动(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "业务包 import psycopg 未被检出"
    assert 违规[0].规则 == "业务包驱动直连"
    assert "psycopg" in 违规[0].说明
    assert "bad.py" in 违规[0].位置


def test_规则一_业务包import其他驱动同样被检出(tmp_path: Path) -> None:
    """反例：``asyncpg`` / ``psycopg2`` 同样违规。"""
    for 驱动 in ("psycopg2", "asyncpg"):
        路径 = _写临时文件(
            tmp_path / "enterprise_agent" / "application" / "bad.py",
            "bad.py",
            f"import {驱动}\n",
        )
        违规 = 规则一_业务包不得直连驱动(路径, 路径.read_text(encoding="utf-8"))
        assert 违规, f"{驱动} 未被检出"


def test_规则一_业务包import_sqlalchemy不误伤(tmp_path: Path) -> None:
    """正例：业务包 import ``sqlalchemy`` 是**合规**的（Spec D10）。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "ok.py",
        "ok.py",
        "from sqlalchemy import select\nfrom sqlalchemy.ext.asyncio import AsyncSession\n",
    )

    assert 规则一_业务包不得直连驱动(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则一_基础设施层import驱动不违规(tmp_path: Path) -> None:
    """正例：``infrastructure/database/`` 可以 import ``psycopg``。

    驱动只在基础设施层出现（SQLAlchemy 引擎由此建连），
    业务包一律走 ORM（Issue #25 第 3 条）。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "database" / "ok.py",
        "ok.py",
        "import psycopg\n",
    )

    assert 规则一_业务包不得直连驱动(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则一_TYPE_CHECKING中的驱动导入同样计入(tmp_path: Path) -> None:
    """反例：``if TYPE_CHECKING:`` 里的驱动 import **同样**算违规。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "harness" / "bad.py",
        "bad.py",
        "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    import psycopg\n",
    )

    违规 = 规则一_业务包不得直连驱动(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "TYPE_CHECKING 块中的驱动 import 未被检出"


# --------------------------------------------------------------------------------------
# 规则五：Redis SDK 归属唯一（Phase 0.5D-01 · EA-05D01-T08 · Issue #35）
# --------------------------------------------------------------------------------------


def test_规则五_业务包import_redis被检出(tmp_path: Path) -> None:
    """反例：业务包 import ``redis`` → 检出（顶层包名前缀匹配）。

    Redis 的归属约束由**规则五**统一表达（归属唯一，比业务包豁免更强），
    因此这里由规则五负责判定。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "bad.py",
        "bad.py",
        "import redis\n",
    )

    违规 = 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "业务包 import redis 未被检出"
    assert 违规[0].规则 == "SDK 归属越界"
    assert "redis" in 违规[0].说明


def test_规则五_业务包import_redis子模块同样被检出(tmp_path: Path) -> None:
    """反例：``import redis.asyncio`` / ``from redis.asyncio import Redis`` 同样违规。

    判定按**顶层包名前缀**匹配 —— 与被导入的具体名字无关。
    """
    for 源码 in ("import redis.asyncio\n", "from redis.asyncio import Redis\n"):
        路径 = _写临时文件(
            tmp_path / "enterprise_agent" / "application" / "bad.py",
            "bad.py",
            源码,
        )
        违规 = 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8"))
        assert 违规, f"{源码.strip()} 未被检出"


def test_规则五_基础设施redis目录import_redis不违规(tmp_path: Path) -> None:
    """正例：``infrastructure/redis/`` 可以 import ``redis``。

    Redis SDK 的合法归属只有基础设施层（Issue #35 第 2 条）。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "redis" / "ok.py",
        "ok.py",
        "from redis.asyncio import Redis\n",
    )

    assert 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则五_业务包经基础设施层引用Redis类型不违规(tmp_path: Path) -> None:
    """正例：业务包**经基础设施层**引用客户端类型 → 不违规。

    ``from enterprise_agent.infrastructure.redis.client import Redis``
    的模块路径顶层是 ``enterprise_agent`` —— 业务包没有直接依赖 Redis SDK。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "application",
        "ok.py",
        "from enterprise_agent.infrastructure.redis.client import Redis\n",
    )

    assert 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则五_shared包import_redis被检出(tmp_path: Path) -> None:
    """反例：``shared/`` import ``redis`` → 检出。

    **这是规则五存在的理由**：``shared/`` 不在规则一的业务包范围内，
    但它同样能自建裸 ``ConnectionPool``，绕过
    :class:`RedactedConnectionPool` 的 ``repr`` 脱敏 —— 明文口令进日志。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared",
        "bad.py",
        "import redis.asyncio\n",
    )

    违规 = 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "shared 包 import redis 未被检出"
    assert 违规[0].规则 == "SDK 归属越界"


def test_规则五_组合层import_redis被检出(tmp_path: Path) -> None:
    """反例：组合层（``apps/``）import ``redis`` → 检出。

    组合层同样不在规则一的业务包范围内。
    """
    路径 = _写临时文件(
        tmp_path / "apps" / "api" / "bad.py",
        "bad.py",
        "from redis.asyncio import Redis\n",
    )

    assert 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8"))


def test_规则五_组合层import_aio_pika被检出(tmp_path: Path) -> None:
    """反例：组合层（``apps/``）import ``aio_pika`` → 检出。

    **Phase 2.0b 切片 B · ADR-0034 D3 第 2 条** —— Worker 消费代码
    一律经 ``runtime/ports/`` 的窄接口拿消息能力，不得直接 import SDK。
    """
    路径 = _写临时文件(
        tmp_path / "apps" / "agent_worker" / "bad.py",
        "bad.py",
        "import aio_pika\n",
    )

    违规 = 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "组合层 import aio_pika 未被检出"


def test_规则五_业务包import_aio_pika被检出(tmp_path: Path) -> None:
    """反例：业务包（``runtime/``）import ``aio_pika`` → 检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "bad.py",
        "bad.py",
        "from aio_pika import connect_robust\n",
    )

    assert 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8"))


def test_规则五_基础设施rabbitmq目录import_aio_pika不违规(tmp_path: Path) -> None:
    """正例：``infrastructure/rabbitmq/`` import ``aio_pika`` → 放行。

    这是 ``aio_pika`` 的**唯一合法归属**（ADR-0034 D3）。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "rabbitmq" / "ok.py",
        "ok.py",
        "import aio_pika\n",
    )

    assert 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则五_其它基础设施子包import_redis被检出(tmp_path: Path) -> None:
    """反例：``infrastructure/database/`` import ``redis`` → 检出。

    「在基础设施层」不等于「在 Redis 归属目录里」—— 归属是**唯一**的。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "database" / "bad.py",
        "bad.py",
        "import redis\n",
    )

    违规 = 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "其它基础设施子包 import redis 未被检出"


def test_规则五_TYPE_CHECKING中的redis导入同样计入(tmp_path: Path) -> None:
    """反例：``if TYPE_CHECKING:`` 里的 redis import **同样**算违规。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared",
        "bad.py",
        "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    import redis\n",
    )

    assert 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8"))


def test_规则五_提到redis的注释不误伤(tmp_path: Path) -> None:
    """正例：注释 / docstring 里提到 ``redis`` **不**算 import。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared",
        "ok.py",
        '"""本模块不直接使用 redis —— 走基础设施层。"""\n\n# 曾经用过 redis，后来移除\n',
    )

    assert 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8")) == []


def test_TYPE_CHECKING标记本身正确() -> None:
    """``类型检查期`` 标记必须**真的**区分两种 import。

    这条断言独立于违规判定 —— 若标记恒为 ``False``，违规判定仍可能
    「因为无条件收集全部 import」而侥幸成立，标记本身却失去意义。
    """
    源码 = (
        "from typing import TYPE_CHECKING\n"
        "import sqlalchemy\n"
        "\n"
        "if TYPE_CHECKING:\n"
        "    import psycopg\n"
    )

    记录 = 收集导入(源码)
    按模块 = {r.模块: r.类型检查期 for r in 记录}

    assert 按模块["sqlalchemy"] is False, "普通 import 不应被标成类型检查期"
    assert 按模块["psycopg"] is True, "TYPE_CHECKING 块内的 import 未被标记"


def test_TYPE_CHECKING的else分支不算类型检查期() -> None:
    """``if TYPE_CHECKING: ... else: ...`` 的 ``else`` 分支是**运行期**路径。"""
    源码 = (
        "from typing import TYPE_CHECKING\n"
        "\n"
        "if TYPE_CHECKING:\n"
        "    import psycopg\n"
        "else:\n"
        "    import asyncpg\n"
    )

    记录 = {r.模块: r.类型检查期 for r in 收集导入(源码)}

    assert 记录["psycopg"] is True
    assert 记录["asyncpg"] is False, "else 分支是运行期路径，不应标成类型检查期"


def test_规则一_注释与文档字符串提到驱动不误伤(tmp_path: Path) -> None:
    """正例：注释 / docstring 里提到 ``psycopg`` **不**算 import。

    这正是必须用 AST 而不是文本 grep 的原因。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "ok.py",
        "ok.py",
        '"""本模块不直接使用 psycopg —— 走 ORM。"""\n\n# 曾经用过 psycopg，后来移除\n',
    )

    assert 规则一_业务包不得直连驱动(路径, 路径.read_text(encoding="utf-8")) == []


# --------------------------------------------------------------------------------------
# 规则二：基础设施不得反向依赖业务层
# --------------------------------------------------------------------------------------


def test_规则二_基础设施import业务层被检出(tmp_path: Path) -> None:
    """反例：``infrastructure`` import ``runtime`` → 检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "bad.py",
        "bad.py",
        "from enterprise_agent.runtime.task.models import AgentTask\n",
    )

    违规 = 规则二_基础设施不得反向依赖业务层(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "基础设施反向依赖业务层未被检出"
    assert 违规[0].规则 == "基础设施反向依赖业务层"
    assert "enterprise_agent.runtime" in 违规[0].说明


def test_规则二_基础设施import_shared不违规(tmp_path: Path) -> None:
    """正例：``shared/`` 是跨层通用基础类型 —— 基础设施可以依赖。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "ok.py",
        "ok.py",
        "from enterprise_agent.shared.exceptions import ResourceNotFoundError\n",
    )

    assert 规则二_基础设施不得反向依赖业务层(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则二_业务包import业务层不违规(tmp_path: Path) -> None:
    """正例：业务层之间的依赖方向由 §3 规定，**不在本守卫范围**。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "application",
        "ok.py",
        "from enterprise_agent.runtime.ports import SomePort\n",
    )

    assert 规则二_基础设施不得反向依赖业务层(路径, 路径.read_text(encoding="utf-8")) == []


# --------------------------------------------------------------------------------------
# 规则三：禁止 create_all / drop_all
# --------------------------------------------------------------------------------------


def test_规则三_create_all被检出() -> None:
    """反例：``metadata.create_all()`` → 检出。"""
    违规 = 规则三_禁止create_all与drop_all("metadata.create_all(engine)\n", "x.py")

    assert 违规
    assert "create_all" in 违规[0].说明


def test_规则三_drop_all被检出() -> None:
    """反例：``metadata.drop_all()`` → 检出。"""
    违规 = 规则三_禁止create_all与drop_all("Base.metadata.drop_all(bind=engine)\n", "x.py")

    assert 违规


def test_规则三_文档字符串提到create_all不误伤() -> None:
    """正例：docstring 里解释「为什么不用 create_all」**不**算调用。"""
    源码 = '"""不使用 create_all —— 表结构变更走版本化 SQL 脚本。"""\n'

    assert 规则三_禁止create_all与drop_all(源码, "x.py") == []


# --------------------------------------------------------------------------------------
# 规则四：动态导入必须显式登记
# --------------------------------------------------------------------------------------


def test_规则四_未登记的动态导入被检出(tmp_path: Path) -> None:
    """反例：未登记的 ``importlib.import_module()`` → 检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "dyn.py",
        "dyn.py",
        "import importlib\n\n模块 = importlib.import_module('os')\n",
    )

    违规 = 规则四_动态导入必须显式登记(路径, 路径.read_text(encoding="utf-8"), {})

    assert 违规, "未登记的动态导入未被检出"
    assert "os" in 违规[0].说明


def test_规则四_已登记的动态导入放行(tmp_path: Path) -> None:
    """正例：白名单登记过的动态导入放行。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "dyn.py",
        "dyn.py",
        "import importlib\n\n模块 = importlib.import_module('os')\n",
    )
    白名单 = {_相对键(路径): frozenset({"os"})}

    assert 规则四_动态导入必须显式登记(路径, 路径.read_text(encoding="utf-8"), 白名单) == []


def test_规则四_from导入的import_module同样被检出(tmp_path: Path) -> None:
    """反例：``from importlib import import_module`` 后的调用 → 检出。

    只认 ``importlib.import_module(...)`` 的写法会被这一形态绕过。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "dyn.py",
        "dyn.py",
        "from importlib import import_module\n\n模块 = import_module('os')\n",
    )

    违规 = 规则四_动态导入必须显式登记(路径, 路径.read_text(encoding="utf-8"), {})

    assert 违规, "from importlib import import_module 的调用未被检出"
    assert "os" in 违规[0].说明


def test_规则四_importlib别名同样被检出(tmp_path: Path) -> None:
    """反例：``import importlib as il`` 后的 ``il.import_module(...)`` → 检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "dyn.py",
        "dyn.py",
        "import importlib as il\n\n模块 = il.import_module('os')\n",
    )

    assert 规则四_动态导入必须显式登记(路径, 路径.read_text(encoding="utf-8"), {})


def test_规则四_非常字面量目标判违规(tmp_path: Path) -> None:
    """反例：目标来自变量 → **判违规**，不得因「扫不到」而放行。

    守卫无法知道运行时导入的是什么 —— 放行等于「扫不到就算过」，
    与本规则的承诺相悖。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "dyn.py",
        "dyn.py",
        "import importlib\n\n名称 = 'os'\n模块 = importlib.import_module(名称)\n",
    )

    违规 = 规则四_动态导入必须显式登记(路径, 路径.read_text(encoding="utf-8"), {})

    assert 违规, "非常字面量的动态导入目标未被检出"
    assert "不是字面量" in 违规[0].说明


def test_规则四_已登记的别名形态放行(tmp_path: Path) -> None:
    """正例：别名形态的动态导入同样能被白名单登记放行。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "dyn.py",
        "dyn.py",
        "from importlib import import_module\n\n模块 = import_module('os')\n",
    )
    白名单 = {_相对键(路径): frozenset({"os"})}

    assert 规则四_动态导入必须显式登记(路径, 路径.read_text(encoding="utf-8"), 白名单) == []


# --------------------------------------------------------------------------------------
# 依赖声明：不得出现 Alembic
# --------------------------------------------------------------------------------------


def _收集依赖声明(数据: dict[str, object]) -> list[str]:
    """收集 ``pyproject.toml`` 中的全部依赖字符串。

    依赖组里允许出现 ``{ include-group = "..." }`` 表 —— 那不是依赖声明本身，
    递归展开即可（展开后的内容仍在同一组内）。
    """
    声明: list[str] = []

    def 展开(条目: list[object]) -> None:
        for 项 in 条目:
            if isinstance(项, str):
                声明.append(项)
            elif isinstance(项, dict):
                嵌套 = 项.get("include-group")
                if isinstance(嵌套, str):
                    子组 = 数据.get("dependency-groups", {})
                    子条目 = 子组.get(嵌套, []) if isinstance(子组, dict) else []
                    if isinstance(子条目, list):
                        展开(子条目)

    项目 = 数据.get("project", {})
    if isinstance(项目, dict):
        生产依赖 = 项目.get("dependencies", [])
        if isinstance(生产依赖, list):
            展开(生产依赖)

    组集合 = 数据.get("dependency-groups", {})
    if isinstance(组集合, dict):
        for 组 in 组集合.values():
            if isinstance(组, list):
                展开(组)

    return 声明


def test_依赖声明中不得出现Alembic() -> None:
    """依赖声明里出现 ``alembic`` → 失败（ADR-0006：开发期不引入迁移框架）。"""
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    数据 = tomllib.loads(pyproject.read_text(encoding="utf-8"))

    声明 = _收集依赖声明(数据)

    违规 = [项 for 项 in 声明 if "alembic" in 项.lower()]
    assert not 违规, f"依赖声明中不得出现 Alembic: {违规}"


# --------------------------------------------------------------------------------------
# 真实源码树回归哨兵
# --------------------------------------------------------------------------------------


def test_真实源码树无架构违规() -> None:
    """对**真实源码树**跑一遍全量判定 —— 作为回归哨兵。"""
    违规 = 扫描目录(源码根, 动态导入白名单, 检查标识符=True)

    assert 违规 == [], "架构违规:\n" + "\n".join(
        f"[{项.规则}] {项.位置} —— {项.说明}" for 项 in 违规
    )


def test_真实组合层无架构违规() -> None:
    """组合层（``apps/``）同样不得出现 ``create_all`` / 未登记的动态导入。"""
    违规 = 扫描目录(组合层根, 动态导入白名单, 检查标识符=True)

    assert 违规 == [], "架构违规:\n" + "\n".join(
        f"[{项.规则}] {项.位置} —— {项.说明}" for 项 in 违规
    )


def test_扫描目录能检出注入的违规(tmp_path: Path) -> None:
    """**扫描函数本身**的有效性：注入违规后必须被扫出来。

    没有这一条，「真实源码树无违规」可能只是**扫描器没生效**的空断言。
    """
    _写临时文件(
        tmp_path / "enterprise_agent" / "runtime",
        "bad.py",
        "import psycopg\n\nBase.metadata.create_all(engine)\n",
    )

    违规 = 扫描目录(tmp_path, {}, 检查标识符=False)

    规则集 = {项.规则 for 项 in 违规}
    assert "业务包驱动直连" in 规则集
    assert "禁止 create_all / drop_all" in 规则集


# --------------------------------------------------------------------------------------
# 规则六：shared/ 不得越层依赖（Phase 0.5E-01 · EA-05E01-T05 · Issue #43）
# --------------------------------------------------------------------------------------


def test_规则六_shared_import接入层被检出(tmp_path: Path) -> None:
    """反例：``shared/`` import ``application/``（接入层）→ 检出。

    **为什么必须守卫**：``shared/`` 是**最底层**的通用基础类型层。
    本阶段的请求上下文载体（``shared/request_context.py``）与异常日志标记
    原语（``shared/exceptions/logging_markers.py``）都是「被接入层写、
    被基础设施层读」的跨层件 —— 一旦 ``shared/`` 反过来 import
    ``application/``，基础设施层就会经由 ``shared/`` 反向依赖接入层，
    依赖方向被反转（规格 D7）。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared",
        "bad.py",
        "from enterprise_agent.application.api.deps import get_settings\n",
    )

    违规 = 规则六_shared不得越层依赖(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "shared import application 未被检出"
    assert 违规[0].规则 == "shared 越层依赖"
    assert "application" in 违规[0].说明
    assert "bad.py" in 违规[0].位置


def test_规则六_shared_import基础设施层被检出(tmp_path: Path) -> None:
    """反例：``shared/`` import ``infrastructure/`` → 检出。

    反向依赖成立与否与「谁读谁」无关：``shared/`` 位于基础设施层**之下**，
    向下依赖任何具体层都是越层。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared",
        "bad.py",
        "from enterprise_agent.infrastructure.config.settings import Settings\n",
    )

    违规 = 规则六_shared不得越层依赖(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "shared import infrastructure 未被检出"


def test_规则六_shared_import业务层同样被检出(tmp_path: Path) -> None:
    """反例：``shared/`` import ``runtime/`` / ``harness/`` → 检出。

    ``shared/`` 在分层图上低于全部业务层 —— 依赖它们同样是越层。
    """
    for 上层 in ("runtime", "harness"):
        路径 = _写临时文件(
            tmp_path / "enterprise_agent" / "shared" / "bad.py",
            "bad.py",
            f"from enterprise_agent.{上层}.ports import SomePort\n",
        )
        违规 = 规则六_shared不得越层依赖(路径, 路径.read_text(encoding="utf-8"))
        assert 违规, f"shared import {上层} 未被检出"


def test_规则六_shared的相对导入同样被检出(tmp_path: Path) -> None:
    """反例：``shared/`` 内的**相对**导入指向接入层 → 检出。

    相对导入必须一并判定 —— 只认绝对导入的守卫能被 ``from ...application``
    一行绕过。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared" / "exceptions",
        "bad.py",
        "from ...application.api.deps import get_settings\n",
    )

    违规 = 规则六_shared不得越层依赖(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "shared 的相对导入未被检出"


def test_规则六_shared导入自身与标准库不违规(tmp_path: Path) -> None:
    """正例：``shared/`` import 标准库 / ``shared.utils`` / ``shared.enums``
    **不违规**。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared",
        "ok.py",
        "import contextvars\n"
        "from dataclasses import dataclass\n"
        "from enterprise_agent.shared.enums import ErrorCategory\n"
        "from enterprise_agent.shared.utils.ids import new_uuid7\n",
    )

    assert 规则六_shared不得越层依赖(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则六_shared的相对导入指向自身不违规(tmp_path: Path) -> None:
    """正例：``shared/`` 内的相对导入指向 ``shared/`` 自身 → 不违规。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared" / "exceptions",
        "ok.py",
        "from ..enums import ErrorCategory\nfrom .logging_markers import mark_exception_logged\n",
    )

    assert 规则六_shared不得越层依赖(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则六_基础设施读取shared不违规(tmp_path: Path) -> None:
    """正例：``infrastructure/logging/`` 读 ``shared/request_context.py``
    **不违规** —— 基础设施 → shared 是**合法的下行依赖**（规格 D7）。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "logging",
        "ok.py",
        "from enterprise_agent.shared.request_context import current_request_id\n",
    )

    assert 规则六_shared不得越层依赖(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则六_非shared文件不参与本规则(tmp_path: Path) -> None:
    """正例：本规则只管 ``shared/`` —— 其它层的依赖方向由其它规则判定。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "application",
        "ok.py",
        "from enterprise_agent.infrastructure.config.settings import Settings\n",
    )

    assert 规则六_shared不得越层依赖(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则六_真实源码树无越层依赖() -> None:
    """真实源码树里的 ``shared/`` **不得**越层依赖（回归哨兵）。"""
    违规 = [
        项
        for 路径 in sorted(源码根.rglob("*.py"))
        if 所属包(路径) == "shared"
        for 项 in 规则六_shared不得越层依赖(路径, 路径.read_text(encoding="utf-8"))
    ]

    assert 违规 == [], "shared 越层依赖:\n" + "\n".join(
        f"[{项.规则}] {项.位置} —— {项.说明}" for 项 in 违规
    )


def test_规则六_扫描目录能检出注入的shared越层依赖(tmp_path: Path) -> None:
    """**扫描函数本身**的有效性：注入 ``shared/`` 越层依赖后必须被扫出来。

    没有这一条，「真实源码树无越层依赖」可能只是**扫描器没生效**的空断言。
    """
    _写临时文件(
        tmp_path / "enterprise_agent" / "shared",
        "bad.py",
        "from enterprise_agent.application.api.deps import get_settings\n",
    )

    违规 = 扫描目录(tmp_path, {}, 检查标识符=False)

    assert "shared 越层依赖" in {项.规则 for 项 in 违规}


def test_白名单登记项与真实源码一致() -> None:
    """白名单条目必须**对得上真实源码** —— 陈旧条目同样算失败。

    否则白名单会随着重构不断积累「早已不存在的许可」。
    """
    实际动态导入: dict[str, set[str]] = {}
    for 根 in (源码根, 组合层根):
        for 路径 in sorted(根.rglob("*.py")):
            源码 = 路径.read_text(encoding="utf-8")
            for _行号, 目标 in 收集动态导入(源码):
                if 目标 is not None:
                    实际动态导入.setdefault(_相对键(路径), set()).add(目标)

    陈旧 = {
        键: sorted(允许 - 实际动态导入.get(键, set()))
        for 键, 允许 in 动态导入白名单.items()
        if 允许 - 实际动态导入.get(键, set())
    }
    assert not 陈旧, f"白名单中存在陈旧条目: {陈旧}"


# --------------------------------------------------------------------------------------
# 规则七：禁止直读环境变量（Phase 0.5F-01 · EA-05F01-T06 · Issue #60）
# --------------------------------------------------------------------------------------


def test_规则七_业务包直读环境变量被检出(tmp_path: Path) -> None:
    """反例：业务包 ``os.environ`` → 检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "bad.py",
        "bad.py",
        "import os\n\n端口 = os.environ.get('EA_PORT')\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "业务包直读 os.environ 未被检出"
    assert 违规[0].规则 == "直读环境变量"
    assert "bad.py" in 违规[0].位置


def test_规则七_os_getenv被检出(tmp_path: Path) -> None:
    """``os.getenv`` 同样是直读环境变量。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "application" / "bad.py",
        "bad.py",
        "import os\n\n端口 = os.getenv('EA_PORT')\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规


def test_规则七_environ下标形态被检出(tmp_path: Path) -> None:
    """``from os import environ`` 之后的 ``environ[...]`` 同样被检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared" / "bad.py",
        "bad.py",
        "from os import environ\n\n端口 = environ['EA_PORT']\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规


def test_规则七_from_os_import_environ本身被检出(tmp_path: Path) -> None:
    """``from os import environ`` 本身就是违规 —— 导入即准备直读。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "harness" / "bad.py",
        "bad.py",
        "from os import environ\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规


def test_规则七_模块别名形态被检出(tmp_path: Path) -> None:
    """``import os as o`` 之后 ``o.environ.get(...)`` 同样被检出。

    **别名不得成为绕过规则的口子** —— 判定按「名字绑定」而非字面量。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "application" / "bad.py",
        "bad.py",
        "import os as o\n\n值 = o.environ.get('EA_LOG_LEVEL')\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规


def test_规则七_from_os_import_getenv被检出(tmp_path: Path) -> None:
    """``from os import getenv`` 之后的调用同样被检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared" / "bad.py",
        "bad.py",
        "from os import getenv\n\n端口 = getenv('EA_PORT')\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规


def test_规则七_environ点访问形态被检出(tmp_path: Path) -> None:
    """``environ.get(...)``（点访问）同样被检出 —— 不止下标形态。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared" / "bad.py",
        "bad.py",
        "from os import environ\n\n值 = environ.get('EA_PORT')\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规


def test_规则七_只导入os模块不算违规(tmp_path: Path) -> None:
    """``import os`` 本身不算违规 —— 用到 ``os.path`` 等与配置无关。

    判定的是**直读环境变量**，不是「导入了 os」。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared" / "ok.py",
        "ok.py",
        "import os\n\n路径 = os.path.join('a', 'b')\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规 == []


def test_规则七_其它基础设施子包直读被检出(tmp_path: Path) -> None:
    """基础设施层**只有** ``infrastructure/config/`` 是合法归属。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "logging" / "bad.py",
        "bad.py",
        "import os\n\n值 = os.environ.get('EA_LOG_LEVEL')\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规


def test_规则七_配置模块直读不违规(tmp_path: Path) -> None:
    """配置模块是**合法归属** —— 它就是配置入口。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "config" / "ok.py",
        "ok.py",
        "import os\n\n值 = os.environ.get('EA_PORT')\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规 == []


def test_规则七_注释与文档字符串提到环境变量不误伤(tmp_path: Path) -> None:
    """文档字符串里正当地提到 ``os.environ`` 不算违规。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "ok.py",
        "ok.py",
        '"""本模块不得使用 os.environ —— 配置入口唯一。"""\n\n'
        "# 若需要读环境变量，请经 infrastructure/config 的 Settings。\n"
        "值 = 1\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规 == []


def test_规则七_组合层直读被检出(tmp_path: Path) -> None:
    """组合层同样不得直读环境变量 —— 它也必须经 ``Settings``。"""
    路径 = _写临时文件(
        tmp_path / "apps" / "api" / "bad.py",
        "bad.py",
        "import os\n\n值 = os.environ.get('EA_PORT')\n",
    )

    违规 = 规则七_禁止直读环境变量(路径, 路径.read_text(encoding="utf-8"))

    assert 违规


def test_规则七_真实源码树无直读环境变量() -> None:
    """回归哨兵 —— ``src/`` 与组合层内**零命中**（验收项 A1）。"""
    违规 = 扫描目录(
        源码根, 动态导入白名单, 检查标识符=True
    ) + 扫描目录(组合层根, 动态导入白名单, 检查标识符=True)

    assert 违规 == [], "架构违规:\n" + "\n".join(
        f"[{项.规则}] {项.位置} —— {项.说明}" for 项 in 违规
    )


# --------------------------------------------------------------------------------------
# 规则五（数据驱动）：SDK 归属表（Phase 0.6-01 · EA-0601-T06 · Issue #68）
# --------------------------------------------------------------------------------------


def _受限条目() -> list[SDK归属]:
    """返回归属表中**已落地且受限**的条目。

    **通用库**（``归属路径段`` 为 ``None``）不参与越界判定，
    **预留条目**（``已落地=False``）依赖尚未落地 —— 两者都不在此列。
    """
    return [
        条目
        for 条目 in SDK归属表.values()
        if 条目.归属路径段 is not None and 条目.已落地
    ]


def test_规则五_归属表可登记多条() -> None:
    """归属表是**数据驱动**的 —— 能登记多条，且受限条目不止一个。"""
    assert len(SDK归属表) >= 2, "归属表应能容纳多条记录"
    assert len(_受限条目()) >= 2, "受限 SDK（唯一归属）应不止一个"


def test_规则五_每条受限记录的正例与反例(tmp_path: Path) -> None:
    """**逐条**验证归属表：正确位置放行、越界位置检出。

    **逐条**而不是抽样 —— 表是数据驱动的，抽样验证等于放任表里
    其它条目出错。
    """
    for 条目 in _受限条目():
        assert 条目.归属路径段 is not None
        归属 = 条目.归属路径段

        合法路径 = _写临时文件(
            tmp_path / "enterprise_agent" / 归属[0] / 归属[1] / "ok.py",
            "ok.py",
            f"import {条目.SDK}\n",
        )
        assert 规则五_SDK归属唯一(合法路径, 合法路径.read_text(encoding="utf-8")) == [], (
            f"{条目.SDK} 在合法归属 {归属} 下被判违规"
        )

        越界路径 = _写临时文件(
            tmp_path / "enterprise_agent" / "shared" / "bad.py",
            "bad.py",
            f"import {条目.SDK}\n",
        )
        违规 = 规则五_SDK归属唯一(越界路径, 越界路径.read_text(encoding="utf-8"))
        assert 违规, f"{条目.SDK} 在越界位置未被检出"
        assert 违规[0].规则 == "SDK 归属越界"
        assert 条目.SDK in 违规[0].说明


def test_规则五_Phase1_0新依赖必须已登记() -> None:
    """**Phase 1.0 引入的三个依赖必须出现在归属表里**。

    登记被误删时，规则五会把 ``import langgraph`` 判成「未登记第三方 SDK」
    —— 那时全绿反而变成了**误报**。因此登记本身要有断言守住。
    """
    for 名称 in ("langgraph", "langchain_core", "httpx"):
        assert 名称 in SDK归属表, f"{名称} 未在 SDK 归属表中登记"
        assert SDK归属表[名称].归属路径段 is None, (
            f"{名称} 登记为**通用库**（无唯一归属路径）—— "
            "图框架与 HTTP 客户端不具备底层存储驱动那种风险"
        )
        assert SDK归属表[名称].已落地 is True, f"{名称} 应标记为已落地"


def test_规则五_通用库允许出现在任意位置(tmp_path: Path) -> None:
    """**通用库**（如 SQLAlchemy）登记后可出现在任何位置 —— 不误伤。

    ORM 是工程内的一等公民（CLAUDE.md §2），业务包 import ``sqlalchemy``
    是合规的（Spec D10）。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "ok.py",
        "ok.py",
        "from sqlalchemy import select\n",
    )

    assert 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则五_预留条目不误报(tmp_path: Path) -> None:
    """**依赖尚未落地**的预留条目 → 不参与越界判定，也不算「未登记」。

    依赖都还没装，自然不会有人 import 它 —— 判违规等于误报。
    """
    预留 = [条目 for 条目 in SDK归属表.values() if not 条目.已落地]
    assert 预留, "归属表应至少保留一条预留条目（依赖尚未落地）"

    for 条目 in 预留:
        路径 = _写临时文件(
            tmp_path / "enterprise_agent" / "shared" / "x.py",
            "x.py",
            f"import {条目.SDK}\n",
        )
        源码 = 路径.read_text(encoding="utf-8")
        assert 规则五_SDK归属唯一(路径, 源码) == [], (
            f"预留条目 {条目.SDK} 被判越界 —— 依赖尚未落地，不应误报"
        )
        assert 规则五_未登记第三方SDK(路径, 源码) == [], (
            f"预留条目 {条目.SDK} 被判未登记 —— 预留条目同样算已登记"
        )


def test_规则五_预留条目与未来资源契约一一对应() -> None:
    """预留条目**必须**来自未来资源接入契约 —— 契约与守卫表不得各写一份。

    **为什么这是一条断言而不是约定**：两处各写一份必然漂移 ——
    契约改了归属路径而守卫表没改，越界判定就会指向错误的目录。
    """
    契约 = list(FUTURE_RESOURCE_CONTRACTS.values())
    未落地契约SDK = {项.sdk for 项 in 契约 if not 项.sdk_landed}
    预留SDK = {条目.SDK for 条目 in SDK归属表.values() if not 条目.已落地}

    assert 预留SDK == 未落地契约SDK, (
        "预留条目与未来资源接入契约不一致 —— "
        f"未落地契约: {sorted(未落地契约SDK)}，预留条目: {sorted(预留SDK)}"
    )


def test_规则五_已落地契约条目转为受限条目() -> None:
    """**已落地**的契约条目必须转成「已落地受限条目」。

    依赖落地前它是「预留」（不参与越界判定）；落地后必须转成
    「受限」—— import 只允许出现在契约登记的归属路径下
    （Phase 2.0b 切片 B · ADR-0034 D3）。
    """
    for 契约 in FUTURE_RESOURCE_CONTRACTS.values():
        条目 = SDK归属表.get(契约.sdk)
        assert 条目 is not None, f"{契约.sdk} 未登记在 SDK 归属表中"
        assert 条目.已落地 is 契约.sdk_landed, (
            f"{契约.sdk} 的「已落地」标记与契约不一致"
        )
        if 契约.sdk_landed:
            assert 条目.归属路径段 == 契约.owner_path, (
                f"{契约.sdk} 的归属路径与契约不一致"
            )

    # 归属路径也必须一致 —— 不只是 SDK 名字对得上。
    for 契约 in FUTURE_RESOURCE_CONTRACTS.values():
        条目 = SDK归属表[契约.sdk]
        assert 条目.归属路径段 == 契约.owner_path, (
            f"{契约.sdk} 的归属路径与契约不一致"
        )


def test_规则五_未登记第三方SDK被检出(tmp_path: Path) -> None:
    """反例：未登记的第三方 SDK 导入 → 检出（「先用再说」不成立）。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared" / "bad.py",
        "bad.py",
        "import pymongo\n",
    )

    违规 = 规则五_未登记第三方SDK(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "未登记的第三方 SDK 未被检出"
    assert 违规[0].规则 == "第三方 SDK 未登记"
    assert "pymongo" in 违规[0].说明


def test_规则五_已登记的通用库不被判未登记(tmp_path: Path) -> None:
    """正例：已登记的通用第三方库 → 不判未登记。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "application" / "ok.py",
        "ok.py",
        "from fastapi import FastAPI\n",
    )

    assert 规则五_未登记第三方SDK(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则五_标准库与工程内部导入不被判未登记(tmp_path: Path) -> None:
    """正例：标准库与工程内部导入 → 不判未登记。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "shared" / "ok.py",
        "ok.py",
        "import json\n"
        "from dataclasses import dataclass\n"
        "from enterprise_agent.shared.enums import ErrorCategory\n",
    )

    assert 规则五_未登记第三方SDK(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则五_shared与组合层的驱动越界被检出(tmp_path: Path) -> None:
    """反例：``shared/`` 与组合层 import 底层驱动 → 检出。

    **这是规则一的缺口**：规则一只覆盖业务包，而 ``shared/`` 与组合层
    同样能自建连接 —— 不补上，缺口就一直敞着。
    """
    for 目录 in (
        tmp_path / "enterprise_agent" / "shared" / "bad.py",
        tmp_path / "apps" / "api" / "bad.py",
    ):
        路径 = _写临时文件(目录, "bad.py", "import psycopg\n")
        违规 = 规则五_SDK归属唯一(路径, 路径.read_text(encoding="utf-8"))
        assert 违规, f"{目录} 处的驱动越界未被检出"
        assert 违规[0].规则 == "SDK 归属越界"


def test_规则五_业务包的驱动越界由规则一报告而非重复报告(tmp_path: Path) -> None:
    """反例：业务包 import 底层驱动 → **规则一**报告，规则五不重复报。

    同一次违规被两条规则各报一次，噪音淹没真问题。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "bad.py",
        "bad.py",
        "import psycopg\n",
    )
    源码 = 路径.read_text(encoding="utf-8")

    assert 规则一_业务包不得直连驱动(路径, 源码)
    assert 规则五_SDK归属唯一(路径, 源码) == []


# --------------------------------------------------------------------------------------
# 规则八：连接池参数不得硬编码（Phase 0.6-01 · EA-0601-T06 · Issue #68）
# --------------------------------------------------------------------------------------


def test_规则八_关键字形式的池参数被检出(tmp_path: Path) -> None:
    """反例：``create_async_engine(url, pool_size=5)`` → 检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "database" / "bad.py",
        "bad.py",
        "def 建引擎(url):\n    return create_async_engine(url, pool_size=5)\n",
    )

    违规 = 规则八_连接池参数不得硬编码(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "硬编码的 pool_size 未被检出"
    assert 违规[0].规则 == "连接池参数硬编码"
    assert "pool_size" in 违规[0].说明


def test_规则八_字典形式的池参数被检出(tmp_path: Path) -> None:
    """反例：``connect_args={"connect_timeout": 10}`` → 检出。

    SQLAlchemy 的连接参数走**字典**而非关键字 —— 只判关键字会漏。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "database" / "bad.py",
        "bad.py",
        "def 建引擎(url):\n"
        "    return create_async_engine(url, connect_args={'connect_timeout': 10})\n",
    )

    违规 = 规则八_连接池参数不得硬编码(路径, 路径.read_text(encoding="utf-8"))

    assert 违规, "硬编码的 connect_timeout 未被检出"


def test_规则八_来自进程配置的池参数不违规(tmp_path: Path) -> None:
    """正例：池参数取自 ``Settings`` → 不违规。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "database" / "ok.py",
        "ok.py",
        "def 建引擎(url, settings):\n"
        "    return create_async_engine(url, pool_size=settings.database_pool_size)\n",
    )

    assert 规则八_连接池参数不得硬编码(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则八_布尔字面量不算池参数(tmp_path: Path) -> None:
    """正例：``bool`` 不是数值 —— ``True`` / ``False`` 不判违规。

    ``bool`` 是 ``int`` 的子类，不排除就会把开关类参数误判成池参数。
    """
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "redis" / "ok.py",
        "ok.py",
        "def 建池(**参数):\n    return ConnectionPool(pool_size=True, **参数)\n",
    )

    assert 规则八_连接池参数不得硬编码(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则八_注释与文档字符串提到池参数不误伤(tmp_path: Path) -> None:
    """正例：注释 / docstring 里提到池参数 → 不违规。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "database" / "ok.py",
        "ok.py",
        '"""池大小来自配置 —— 不得写死 pool_size=5。"""\n\n# 曾经硬编码 pool_size=5\n',
    )

    assert 规则八_连接池参数不得硬编码(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则八_配置项的默认值不违规() -> None:
    """正例：``Settings`` 里的**配置默认值**不是硬编码。

    ``database_pool_size: int = 5`` 是配置的默认值 —— 配置的**唯一来源**
    恰恰就在这里（规格 D7(4)）。
    """
    路径 = _写临时文件(
        Path("/tmp") / "ea_pool_default_check.py",
        "ea_pool_default_check.py",
        "class Settings:\n    database_pool_size: int = 5\n",
    )

    assert 规则八_连接池参数不得硬编码(路径, 路径.read_text(encoding="utf-8")) == []


def test_规则八_真实源码树无硬编码池参数() -> None:
    """回归哨兵 —— 真实源码树里的池参数**全部**来自进程配置。"""
    违规 = 扫描目录(
        源码根, 动态导入白名单, 检查标识符=True
    ) + 扫描目录(组合层根, 动态导入白名单, 检查标识符=True)

    assert not [项 for 项 in 违规 if 项.规则 == "连接池参数硬编码"], "池参数不得硬编码"


def test_扫描目录能检出注入的归属与池参数违规(tmp_path: Path) -> None:
    """**扫描函数本身**的有效性：注入违规后必须被扫出来。

    没有这一条，「真实源码树无违规」可能只是**扫描器没生效**的空断言。
    """
    _写临时文件(
        tmp_path / "enterprise_agent" / "shared",
        "bad.py",
        "import pymongo\nimport psycopg\n",
    )
    _写临时文件(
        tmp_path / "apps" / "api",
        "bad.py",
        "from redis.asyncio import Redis\n",
    )
    _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure" / "database",
        "bad.py",
        "create_async_engine(url, pool_size=5)\n",
    )

    规则集 = {项.规则 for 项 in 扫描目录(tmp_path, {}, 检查标识符=False)}

    assert "第三方 SDK 未登记" in 规则集
    assert "SDK 归属越界" in 规则集
    assert "连接池参数硬编码" in 规则集


# --------------------------------------------------------------------------------------
# 规则九：生产代码的标识符必须用英文（Phase 0.7-01）
# --------------------------------------------------------------------------------------


def test_规则九_中文函数名被检出(tmp_path: Path) -> None:
    """反例：生产代码出现中文函数名 → 检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure",
        "bad.py",
        "def 探测数据库() -> None:\n    pass\n",
    )

    违规 = 规则九_生产标识符必须英文(路径, 路径.read_text(encoding="utf-8"))

    assert 违规
    assert 违规[0].规则 == "生产标识符含中文"


def test_规则九_中文变量与属性名被检出(tmp_path: Path) -> None:
    """反例：中文赋值目标 / 属性名 → 检出。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure",
        "bad.py",
        "def run() -> None:\n    计数 = 1\n    对象.属性 = 计数\n",
    )

    违规 = 规则九_生产标识符必须英文(路径, 路径.read_text(encoding="utf-8"))

    assert len(违规) == 2, f"应检出中文变量与中文属性各一处，实际 {违规}"


def test_规则九_英文标识符与中文文案不误伤(tmp_path: Path) -> None:
    """英文标识符 + 中文注释 / 字符串 / 文档字符串 → **不判违规**。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "infrastructure",
        "good.py",
        '"""中文模块说明。"""\n\n\ndef run(value: int) -> str:\n'
        '    """中文文档字符串。"""\n'
        '    # 中文注释\n'
        '    return "中文文案"\n',
    )

    违规 = 规则九_生产标识符必须英文(路径, 路径.read_text(encoding="utf-8"))

    assert 违规 == []


def test_规则九_真实源码树与组合层无中文标识符() -> None:
    """回归哨兵 —— 生产代码的标识符**全部**是英文。"""
    违规 = 扫描目录(源码根, 动态导入白名单, 检查标识符=True) + 扫描目录(
        组合层根, 动态导入白名单, 检查标识符=True
    )

    assert not [项 for 项 in 违规 if 项.规则 == "生产标识符含中文"], (
        "生产代码标识符必须用英文:\n"
        + "\n".join(f"{项.位置} —— {项.说明}" for 项 in 违规)
    )


# --------------------------------------------------------------------------------------
# 规则十：版本化 SQL 脚本不得出现 Checkpointer 的内部表名
#   （Phase 2.0c · 切片 C · EA-2C0-T08 · ADR-0042 D13 / ADR-0015 默认项 9）
# --------------------------------------------------------------------------------------


#: Checkpointer 的**内部表名** —— 由上游 ``.setup()`` 建，本仓库**一个字都不许碰**。
#:
#: **为什么是断言而不是注释** —— ADR-0015 默认采用项 9 把它写成了文档里的一句话；
#: 文档不会阻止任何人把上游的 DDL 抄进本仓库。抄一份就多一份**真相源**，
#: 上游一改迁移，本仓库那份就静默漂移。
CHECKPOINTER内部表名 = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")

#: 版本化 SQL 脚本所在目录（**仓库根**的 ``scripts/sql/``）。
#:
#: **路径必须指向仓库根** —— ``源码根`` 是 ``backend/src/enterprise_agent``，
#: 往上两级只到 ``backend/``；脚本在**仓库根**的 ``scripts/`` 下
#: （``backend/`` 的上一级）。指错一层会让这条断言变成**空断言**。
版本化脚本目录 = 源码根.parent.parent.parent / "scripts" / "sql"


def 规则十_版本化脚本不得建Checkpointer内部表() -> list[违规记录]:
    """``scripts/sql/`` 下的脚本**不得出现** Checkpointer 的内部表名。

    **只看可执行语句，不看注释** —— 脚本的**注释**里可以（也应该）
    说明「这些表由上游建、本仓库不碰」（否则读者无从知道这条边界）；
    真正要禁止的是**本仓库真的去建它们**。

    因此判定前**先剥掉行注释**（``--`` 开头及行尾注释），
    再看剩余的**可执行文本**里有没有这些表名。
    """
    违规: list[违规记录] = []
    for 脚本 in sorted(版本化脚本目录.glob("V*.sql")):
        正文 = _剥掉行注释(脚本.read_text(encoding="utf-8"))
        for 表名 in CHECKPOINTER内部表名:
            if 表名 in 正文:
                违规.append(
                    违规记录(
                        规则="版本化脚本出现 Checkpointer 内部表名",
                        位置=str(脚本),
                        说明=(
                            f"脚本里出现了 {表名!r} —— Checkpointer 的内部表"
                            "由上游 .setup() 创建，本仓库只建空 Schema"
                        ),
                    )
                )
    return 违规


def test_规则十_版本化脚本不含Checkpointer内部表名() -> None:
    """回归哨兵 —— 本仓库的 DDL **只建空 Schema**（验收 A22）。"""
    违规 = 规则十_版本化脚本不得建Checkpointer内部表()

    assert 违规 == [], "架构违规:\n" + "\n".join(
        f"[{项.规则}] {项.位置} —— {项.说明}" for 项 in 违规
    )


def _剥掉行注释(正文: str) -> str:
    """剥掉 SQL 的行注释（``--`` 到行尾）。

    **为什么剥** —— 脚本的注释里**应该**出现这些表名（解释「它们由上游建」）；
    要禁止的是**真的去建**。

    :param 正文: 脚本文本。
    :return: 只含可执行语句的文本。
    """
    保留行: list[str] = []
    for 行 in 正文.splitlines():
        去掉 = 行.split("--", 1)[0]
        if 去掉.strip():
            保留行.append(去掉)
    return "\n".join(保留行)


def test_规则十_能检出注入的表名(tmp_path: Path) -> None:
    """**变异检验** —— 往脚本里塞一个表名，断言必须失败。

    **没有这一条，「脚本不含表名」可能只是**扫错了目录**的空断言。
    """
    # —— 直接对临时脚本跑同款判定 ——
    脚本 = tmp_path / "V9999__bad.sql"
    脚本.write_text("CREATE TABLE checkpoints (id text);\n", encoding="utf-8")

    正文 = _剥掉行注释(脚本.read_text(encoding="utf-8"))
    命中 = [表名 for 表名 in CHECKPOINTER内部表名 if 表名 in 正文]

    assert 命中 == ["checkpoints"]


# --------------------------------------------------------------------------------------
# 规则十一：Harness 不得直接写事件表
#   （Phase 2.0c · 切片 C · EA-2C0-T08 · ADR-0042 D4 / 验收 A10）
# --------------------------------------------------------------------------------------


def 规则十一_harness不得碰事件仓储() -> list[违规记录]:
    """``harness/`` 下**不得** import ``runtime.event`` 的仓储 / 实现模块。

    **Harness 只经 ``EventPort``（``runtime.ports.event_port``）发布事件** ——
    落库、``seq`` 分配与 Redis 通知都是 Runtime 侧 Event Manager 的职责
    （ADR-0042 D4）。Harness 直接摸仓储就绕过了 ``seq`` 的分配权。
    """
    违规: list[违规记录] = []
    for 路径 in sorted((源码根 / "harness").rglob("*.py")):
        源码 = 路径.read_text(encoding="utf-8")
        for 名字 in _收集导入模块名(源码):
            if not 名字.startswith("enterprise_agent.runtime.event"):
                continue
            if 名字 in (
                "enterprise_agent.runtime.ports.event_port",
                # **纯枚举模块** —— 零依赖、无仓储、无 ORM；
                # Harness 取事件类型的**唯一取值源**就靠它。
                "enterprise_agent.runtime.event.types",
            ):
                continue
            违规.append(
                违规记录(
                    规则="Harness 直连事件仓储",
                    位置=f"{路径}:{_首个导入行号(源码, 名字)}",
                    说明=(
                        f"Harness 不得 import {名字} —— 事件只经 EventPort 发布"
                    ),
                )
            )
    return 违规


def _收集导入模块名(源码: str) -> list[str]:
    """收集源码里的全部导入目标（绝对导入的模块路径）。"""
    名字列表: list[str] = []
    for 节点 in ast.walk(ast.parse(源码)):
        if isinstance(节点, ast.ImportFrom) and 节点.module and 节点.level == 0:
            名字列表.append(节点.module)
    return 名字列表


def _首个导入行号(源码: str, 模块名: str) -> int:
    """取某个模块名首次出现的行号（诊断用）。"""
    for 节点 in ast.walk(ast.parse(源码)):
        if (
            isinstance(节点, ast.ImportFrom)
            and 节点.module == 模块名
            and 节点.level == 0
        ):
            return 节点.lineno
    return 0


def 规则十一之镜像_runtime恢复不得碰事件仓储() -> list[违规记录]:
    """``runtime/recovery/`` 下**不得** import ``runtime.event`` 的仓储 / 实现模块。

    **这是规则十一的镜像**（Phase 2.0d · 切片 D · ADR-0044）——
    恢复动作发事件**经** ``EventPort``，**不直接**写
    ``runtime.event.repository``；否则 ``seq`` 的分配权被绕开。

    **只管 ``runtime/recovery/``** —— Runtime 内部其它模块
    （如 ``runtime/event/manager.py`` 本身）当然要碰事件仓储；
    这条规则约束的是**恢复这条链路**上的模块。
    """
    违规: list[违规记录] = []
    for 路径 in sorted((源码根 / "runtime" / "recovery").rglob("*.py")):
        源码 = 路径.read_text(encoding="utf-8")
        for 名字 in _收集导入模块名(源码):
            if not 名字.startswith("enterprise_agent.runtime.event"):
                continue
            if 名字 in (
                "enterprise_agent.runtime.ports.event_port",
                # **纯枚举模块** —— 零依赖、无仓储、无 ORM。
                "enterprise_agent.runtime.event.types",
            ):
                continue
            违规.append(
                违规记录(
                    规则="恢复链路直连事件仓储",
                    位置=f"{路径}:{_首个导入行号(源码, 名字)}",
                    说明=(
                        f"runtime/recovery/ 不得 import {名字} —— "
                        "恢复动作发事件只经 EventPort"
                    ),
                )
            )
    return 违规


def test_规则十一之镜像_恢复链路不碰事件仓储() -> None:
    """回归哨兵 —— 恢复动作只经 ``EventPort`` 发事件（ADR-0044）。"""
    违规 = 规则十一之镜像_runtime恢复不得碰事件仓储()

    assert 违规 == [], "架构违规:\n" + "\n".join(
        f"[{项.规则}] {项.位置} —— {项.说明}" for 项 in 违规
    )


def test_规则十一之镜像_能检出注入的仓储导入(tmp_path: Path) -> None:
    """**变异检验** —— 往恢复模块里 import 事件仓储，断言必须失败。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "recovery",
        "bad.py",
        "from enterprise_agent.runtime.event.repository import EventRepository\n",
    )

    源码 = 路径.read_text(encoding="utf-8")
    命中 = [
        名字
        for 名字 in _收集导入模块名(源码)
        if 名字.startswith("enterprise_agent.runtime.event")
        and 名字
        not in (
            "enterprise_agent.runtime.ports.event_port",
            "enterprise_agent.runtime.event.types",
        )
    ]

    assert 命中 == ["enterprise_agent.runtime.event.repository"]


def test_规则十一_harness不碰事件仓储() -> None:
    """回归哨兵 —— Harness 只经 ``EventPort`` 发布事件（验收 A10）。"""
    违规 = 规则十一_harness不得碰事件仓储()

    assert 违规 == [], "架构违规:\n" + "\n".join(
        f"[{项.规则}] {项.位置} —— {项.说明}" for 项 in 违规
    )


def test_规则十一_能检出注入的仓储导入(tmp_path: Path) -> None:
    """**变异检验** —— Harness 里 import 事件仓储，断言必须失败。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "harness" / "bad.py",
        "bad.py",
        "from enterprise_agent.runtime.event.repository import EventRepository\n",
    )

    源码 = 路径.read_text(encoding="utf-8")
    命中 = [
        名字
        for 名字 in _收集导入模块名(源码)
        if 名字.startswith("enterprise_agent.runtime.event")
        and 名字
        not in (
            "enterprise_agent.runtime.ports.event_port",
            "enterprise_agent.runtime.event.types",
        )
    ]

    assert 命中 == ["enterprise_agent.runtime.event.repository"]


def test_规则十二_runtime导入harness或langgraph被检出(tmp_path: Path) -> None:
    """**变异检验** —— Runtime 里 import 上层或图框架，断言必须失败。"""
    for 源码 in (
        "from enterprise_agent.harness.graph.nodes import build_generate\n",
        "from langgraph.graph import StateGraph\n",
    ):
        路径 = _写临时文件(
            tmp_path / "enterprise_agent" / "runtime" / "bad.py", "bad.py", 源码
        )
        违规 = 规则十二_runtime不得依赖上层与图框架(路径, 路径.read_text(encoding="utf-8"))
        assert 违规, f"未被检出：{源码.strip()}"


def test_规则十二_runtime不误伤自身与ports(tmp_path: Path) -> None:
    """Runtime import **自身**与 **Ports** → **不判违规**。"""
    路径 = _写临时文件(
        tmp_path / "enterprise_agent" / "runtime" / "ok.py",
        "ok.py",
        "from enterprise_agent.runtime.ports.event_port import EventPort\n"
        "from enterprise_agent.runtime.event.models import AgentEvent\n",
    )

    assert 规则十二_runtime不得依赖上层与图框架(路径, 路径.read_text(encoding="utf-8")) == []
