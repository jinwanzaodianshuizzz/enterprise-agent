"""Docker Compose 编排契约测试（**静态解析，不依赖 Docker 守护进程**）。

（Phase 0.7-01 · EA-0701-T09）

覆盖验收标准：A28 / A29 / A30 的可自动化部分。

断言内容（规格 §9.3）：

* 每个服务都定义了 ``healthcheck``，且含
  ``test`` / ``interval`` / ``timeout`` / ``retries`` / ``start_period``；
* 当前**不存在应用服务**（断言服务名集合不含 ``api`` / ``agent_worker`` 等）
  —— 锁定「compose 不含应用容器」这一现状；
* 依赖顺序使用 ``condition: service_healthy`` 而非裸 ``depends_on`` 列表。

**容器健康检查与应用 Readiness 是两回事**（规格 §9.2）：前者判「容器进程
是否正常」，后者判「应用能否接业务流量」；本文件锁的是**前者**的编排约定。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = [pytest.mark.unit, pytest.mark.contract]

#: 编排文件所在目录（仓库根目录下的 ``deploy/compose``）。
编排目录 = Path(__file__).resolve().parents[3] / "deploy" / "compose"

#: 被校验的编排文件 —— 开发栈与测试栈。
编排文件 = ("compose.yaml", "compose.test.yaml")

#: healthcheck 必填字段 —— 缺一项即判失败。
必填健康检查字段 = ("test", "interval", "timeout", "retries", "start_period")

#: **当前不存在**的应用服务名 —— 落地应用镜像时该断言需被显式改写。
应用服务名 = (
    "api",
    "agent_worker",
    "tool_worker",
    "rag_worker",
    "scheduler",
    "maintenance_worker",
)


def _读取(文件名: str) -> Any:
    """解析编排文件 —— 返回解析结果本身（形状由调用方断言）。"""
    路径 = 编排目录 / 文件名
    return yaml.safe_load(路径.read_text(encoding="utf-8"))


def _服务集合(文件名: str) -> dict[str, Any]:
    """取出编排文件里的全部服务定义。"""
    文档 = _读取(文件名)
    服务 = 文档.get("services")
    assert isinstance(服务, dict), f"{文件名} 缺少 services 段"
    return 服务


@pytest.mark.parametrize("文件名", 编排文件)
def test_编排文件可被解析(文件名: str) -> None:
    """编排文件是**合法 YAML** —— 解析失败即视为编排契约破损。"""
    文档 = _读取(文件名)

    assert isinstance(文档, dict)
    assert 文档.get("services"), f"{文件名} 没有定义任何服务"


@pytest.mark.parametrize("文件名", 编排文件)
def test_每个服务都定义了健康检查(文件名: str) -> None:
    """每个服务都必须有 ``healthcheck`` —— 防止将来新增服务漏配。"""
    for 名字, 定义 in _服务集合(文件名).items():
        健康检查 = 定义.get("healthcheck")
        assert 健康检查 is not None, f"{文件名} 的服务 {名字} 没有定义 healthcheck"


@pytest.mark.parametrize("文件名", 编排文件)
def test_健康检查字段齐全(文件名: str) -> None:
    """``healthcheck`` 必须含 ``test`` / ``interval`` / ``timeout`` / ``retries`` /
    ``start_period``。

    ``start_period`` 一并断言 —— 启动期容器尚未就绪时的失败**不算**不健康，
    没有它，编排会在启动窗口内误判。
    """
    for 名字, 定义 in _服务集合(文件名).items():
        健康检查 = 定义.get("healthcheck") or {}
        for 字段 in 必填健康检查字段:
            assert 字段 in 健康检查, (
                f"{文件名} 的服务 {名字} 的 healthcheck 缺少 {字段}"
            )


@pytest.mark.parametrize("文件名", 编排文件)
def test_编排中不存在应用服务(文件名: str) -> None:
    """当前编排**只含基础设施**，不含应用容器。

    这条断言锁定的是**现状**：本阶段没有应用镜像，
    新增一个跑不起来的应用服务只会制造噪音。
    将来落地应用服务时，该断言会被**显式改写**（不是悄悄删掉）。
    """
    服务名集合 = set(_服务集合(文件名))

    for 名字 in 应用服务名:
        assert 名字 not in 服务名集合, (
            f"{文件名} 出现了应用服务 {名字} —— 本阶段不应有应用容器"
        )


@pytest.mark.parametrize("文件名", 编排文件)
def test_依赖顺序使用服务健康条件(文件名: str) -> None:
    """``depends_on`` 必须用 ``condition: service_healthy`` —— 不用裸列表。

    裸列表只保证「启动顺序」，不保证「**已就绪**」——
    应用容器会在基础设施还没准备好时就开始连接。
    """
    for 名字, 定义 in _服务集合(文件名).items():
        依赖 = 定义.get("depends_on")
        if 依赖 is None:
            continue
        assert isinstance(依赖, dict), (
            f"{文件名} 的服务 {名字} 的 depends_on 是裸列表 —— "
            "应改用 condition: service_healthy"
        )
        for 被依赖, 条件 in 依赖.items():
            assert isinstance(条件, dict), (
                f"{文件名} 的服务 {名字} 对 {被依赖} 的依赖缺少条件"
            )
            assert 条件.get("condition") == "service_healthy", (
                f"{文件名} 的服务 {名字} 对 {被依赖} 的依赖条件不是 service_healthy"
            )
