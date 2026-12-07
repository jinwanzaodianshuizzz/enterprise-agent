"""基础设施资源的**接入契约**（RabbitMQ 已落地，Milvus / MinIO 预留）。

（Phase 0.6-01 · EA-0601-T08 · Issue #70；RabbitMQ 于 Phase 2.0b
切片 B · EA-2B0-T02 落地）

**为什么要有这个模块**：规格 §4.2 把「接入 RabbitMQ / Milvus / MinIO
时必须满足什么」写成了文档里的约定 —— 文档不会阻止任何人重新发明
「谁建、谁持有、谁释放、失败怎么办」。本模块把这些约定变成**仓库里
可评审、可断言的数据**：落地时，契约条款就是实现与评审的对照表。

**当前落地状态**：

====================  ==============================  ==========================
资源                  SDK                             状态
====================  ==============================  ==========================
``rabbitmq``          ``aio_pika``                    **已落地**（``sdk_landed=True``）
``checkpointer``      ``langgraph.checkpoint.postgres`` **已落地**（``sdk_landed=True``）
``milvus``            ``pymilvus``                    预留
``minio``             ``minio``                       预留
====================  ==============================  ==========================

**已落地的资源仍留在本表** —— 契约不是「待办清单」，而是**形状定义**：
它描述「这类资源必须长什么样」，与该资源是否已经落地无关。
``sdk_landed`` 只影响**架构守卫的越界判定**：依赖尚未落地时不参与判定
（不误报），落地后转为**受限条目**（import 只允许出现在 ``owner_path`` 下）。

**仍未做的事**：

* **不实现** ``MilvusResource`` / ``MinIOResource``；
* **不引入** ``pymilvus`` / ``minio`` 依赖；
* **不新增**这两类资源的配置项、环境变量模板条目、测试栈实例。

**为什么不放在 ``lifecycle.py``**：那个模块讲的是「已被生命周期管理的
资源」的通用协议；本模块讲的是「这一类资源必须满足的形状」。
两者是「怎么管」与「长什么样」的区别，混在一起会让通用协议背上
具体资源的细节。

**为什么契约住在基础设施层**：契约描述的是**基础设施客户端**的形状 ——
谁创建、谁持有、谁释放、测试怎么隔离。定义方与实现方同层（与
:mod:`enterprise_agent.infrastructure.lifecycle` 同一立场），
Application 层**向下依赖**它，不产生反向依赖。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ResourceContract:
    """一类未来资源的接入契约。

    **字段是「将来必须满足的形状」**，不是运行期状态 —— 本阶段没有
    任何客户端实现，这些字段只被评审与断言使用。

    * ``name`` —— 资源标识（如 ``rabbitmq``）。
    * ``sdk`` —— 将要使用的第三方 SDK **import 名**（可带点）。
      **契约里写名字不等于引入依赖** —— 依赖在其模块真正落地时才加入。
    * ``distribution`` —— 该 SDK 的**发行名**（PyPI 包名）——
      **默认与 ``sdk`` 相同**。两者不同的情形真实存在：
      ``langgraph-checkpoint-postgres``（发行名）的实现被上游包装在
      ``langgraph.checkpoint.postgres``（import 名）下。
      依赖声明与「装不装得上」的比对**用发行名**，归属判定**用 import 名**。
    * ``owner_path`` —— 该 SDK 未来**唯一合法**的实现归属路径
      （基础设施层之下）。与架构守卫的 SDK 归属表一一对应。
    * ``connection_scope`` / ``channel_scope`` / ``client_scope`` ——
      持有的粒度：``process``（进程级单例）/ ``scope``（作用域内）。
      ``None`` 表示该维度对本资源不适用。
    * ``release_order`` —— 释放顺序，**先到先关**。
    * ``lazy_connect`` —— 是否遵循惰性连接原则（建立进程内对象时
      不要求连上远端）。
    * ``lazy_connect_exception`` —— 是否是惰性连接原则的**例外**
      （订阅型资源：必须先连通才能开始工作）。
    * ``separate_from_builtin_minio`` —— 该资源自带的 MinIO 是否与
      **应用侧** MinIO 是两个独立实例。
    * ``test_isolation_unit`` —— 测试隔离单位（``collection`` /
      ``bucket`` / ``None``）。
    * ``rules`` —— 契约条款文本，**供评审直接阅读**。
    * ``sdk_landed`` —— **依赖是否已落地**。``False`` 时该 SDK 只是
      「将来要用的预留条目」，不参与架构守卫的越界判定（依赖都还没装，
      自然不会有人 import 它 —— 不误报）；``True`` 时它是**已落地受限条目**，
      import 只允许出现在 ``owner_path`` 下。
    """

    name: str
    sdk: str
    owner_path: tuple[str, ...]
    rules: tuple[str, ...]
    #: **发行名**（PyPI 包名）—— 默认与 ``sdk`` 相同。
    distribution: str | None = None
    connection_scope: str | None = None
    channel_scope: str | None = None
    client_scope: str | None = None
    release_order: tuple[str, ...] = ()
    lazy_connect: bool = True
    lazy_connect_exception: bool = False
    separate_from_builtin_minio: bool = False
    test_isolation_unit: str | None = None
    sdk_landed: bool = False


#: **HEALTH_CHECK_COMMON_CLAUSES**（规格 §13.2）—— 适用于**全部**未来资源。
#:
#: 这三条与具体组件无关，任何资源接入时都必须满足；它们被拼进每条
#: 契约的 ``rules``，让契约**自包含** —— 评审时只看一条契约就能看到
#: 全部要求，不必跨处拼装。
HEALTH_CHECK_COMMON_CLAUSES: tuple[str, ...] = (
    "健康检查**不新建客户端 / 连接池** —— 一律复用资源已持有的连接",
    "健康检查**有超时边界**；失败归一化为**原因枚举**，不透出异常原文",
    "健康检查结果按 **TTL 缓存**、**并发合并**；**失败也缓存**",
)


#: **未来资源接入契约表** —— 资源标识 → 契约。
#:
#: 与架构守卫的 SDK 归属表**一一对应**：守卫表里那些「依赖尚未落地」
#: 的预留条目，其 SDK 与归属路径正是这里登记的（守卫条目直接引用
#: 本表的 ``sdk`` 与 ``owner_path``，避免两处各写一份而漂移）。
FUTURE_RESOURCE_CONTRACTS: dict[str, ResourceContract] = {
    "rabbitmq": ResourceContract(
        name="rabbitmq",
        sdk="aio_pika",
        owner_path=("infrastructure", "rabbitmq"),
        connection_scope="process",
        channel_scope="scope",
        release_order=("channel", "connection"),
        lazy_connect=False,
        lazy_connect_exception=True,
        # **已落地**（Phase 2.0b 切片 B · EA-2B0-T02）——
        # ``aio_pika`` 进入生产依赖，适配器已在 ``infrastructure/rabbitmq/``
        # 落地。SDK 归属表据此把该条目从「预留」转为「已落地受限条目」，
        # 规则五开始对它做越界判定（ADR-0034 D3）。
        sdk_landed=True,
        rules=(
            "进程级持有**一个**鲁棒连接；连接由资源负责关闭",
            "**Channel 不进程级共享** —— 由使用方在自己的作用域内创建并关闭"
            "（Channel 不是并发安全的，跨协程共享是常见事故源）",
            "释放顺序：**先关 Channel 再关连接**",
            "**订阅型资源是惰性连接原则的例外** —— 消费进程必须先连通才能开始工作；"
            "其启动期连通性要求、失败重试与优雅停机语义属 Phase 2 决策",
            "不把 aio-pika 类型泄漏到 Harness / Application 层 —— "
            "经 runtime/ports/ 或等价窄接口暴露",
            "健康检查复用**进程级已有连接**判断通道可用性，必要时对已知 "
            "exchange / queue 做一次 passive 声明；**不新建连接**",
            *HEALTH_CHECK_COMMON_CLAUSES,
        ),
    ),
    "checkpointer": ResourceContract(
        name="checkpointer",
        # **发行名与 import 名不同** —— 发行包是 ``langgraph-checkpoint-postgres``
        # （3.2.1），但上游把实现包装在 ``langgraph.checkpoint.postgres`` 下，
        # 因此**源码里 import 的是后者**。归属表登记的是 **import 名**
        # （守卫判定的是 import 语句的模块路径）。
        sdk="langgraph.checkpoint.postgres",
        distribution="langgraph-checkpoint-postgres",
        owner_path=("infrastructure", "database"),
        client_scope="process",
        release_order=("pool",),
        # **启动期必须连通** —— `.setup()` 要在 Worker 启动时建表；
        # 连不上就是「起不来」，不是「起来再退化」。
        lazy_connect=False,
        lazy_connect_exception=True,
        rules=(
            "**只在 Worker 进程装配** —— API 进程不跑图，不装 Checkpointer"
            "（ADR-0042 D11）",
            "**内部表由上游 `.setup()` 创建** —— 本仓库的版本化 SQL 脚本"
            "**只建空 Schema**（`checkpointer`），一个字都不碰上游的表"
            "（ADR-0015 默认采用项 9）",
            "上游硬约束：`autocommit=True` + `row_factory=dict_row` —— "
            "否则建表不落库、行访问抛 `TypeError`",
            "连接串经 `search_path` 指向 `checkpointer` Schema —— 上游的建表与"
            "查询语句**不带 Schema 前缀**，靠 `search_path` 定位",
            "释放顺序：**先关连接池**（池由 Checkpointer 独占）",
            "健康检查复用**池中已有连接**判断可用性，**不新建连接**",
            *HEALTH_CHECK_COMMON_CLAUSES,
        ),
        # **已落地**（Phase 2.0c 切片 C · EA-2C0-T01）——
        # ``langgraph-checkpoint-postgres`` 进入生产依赖，
        # 适配器落在 ``infrastructure/database/checkpointer.py``。
        # SDK 归属表据此把该条目转为「已落地受限条目」，
        # 规则五开始对它做越界判定（ADR-0042 D13）。
        sdk_landed=True,
    ),
    "milvus": ResourceContract(
        name="milvus",
        sdk="pymilvus",
        owner_path=("infrastructure", "milvus"),
        client_scope="process",
        separate_from_builtin_minio=True,
        test_isolation_unit="collection",
        rules=(
            "客户端由**进程内单例**持有；RAG Worker 与 API 进程**各自持有自己的一份**，"
            "不跨进程共享",
            "应用侧 MinIO 与 **Milvus 自带的 MinIO 是两个独立实例**，不共享",
            "资源 stop() 关闭客户端",
            "测试用**逐用例独立 collection**"
            "（与 Redis 逐用例 key 前缀、PG 逐用例临时库同一纪律）",
            "不把 pymilvus 类型泄漏到上层 —— 经 Integration 层 Adapter 暴露",
            "健康检查执行**只读元数据读取**（如 ``list_collections()``）；"
            "**不写入**",
            *HEALTH_CHECK_COMMON_CLAUSES,
        ),
    ),
    "minio": ResourceContract(
        name="minio",
        sdk="minio",
        owner_path=("infrastructure", "storage"),
        client_scope="process",
        test_isolation_unit="bucket",
        rules=(
            "客户端由**进程内单例**持有",
            "资源 stop() 关闭客户端",
            "测试用**逐用例独立 bucket**",
            "不把 minio 类型泄漏到上层 —— 经 Integration 层 Adapter 暴露",
            "健康检查执行**只读元数据读取**（如 ``list_buckets()``）；"
            "**不写入**",
            *HEALTH_CHECK_COMMON_CLAUSES,
        ),
    ),
}


def find_contract(name: str) -> ResourceContract:
    """按资源标识取出接入契约。

    :param name: 资源标识（如 ``rabbitmq``）。
    :raises KeyError: 未登记的资源 —— 装配异常，不猜。
    """
    contract = FUTURE_RESOURCE_CONTRACTS.get(name)
    if contract is None:
        known = "、".join(sorted(FUTURE_RESOURCE_CONTRACTS))
        raise KeyError(f"未登记的未来资源接入契约：{name}（已知资源：{known}）")
    return contract


__all__ = [
    "FUTURE_RESOURCE_CONTRACTS",
    "HEALTH_CHECK_COMMON_CLAUSES",
    "ResourceContract",
    "find_contract",
]
