"""API 进程入口（组合层）。

``backend/apps/`` 是**进程组合层**（与 ``agent_worker`` 等入口同语义）：
进程在这里完成依赖装配与启动，应用对象本身由
``enterprise_agent.application.api.app.create_app()`` 构造。

两种启动方式：

.. code-block:: bash

    # 方式一：直接由 ASGI 服务器加载（容器部署推荐）
    uvicorn enterprise_agent.application.api.main:app --host 0.0.0.0 --port 8000

    # 方式二：由本模块启动 uvicorn（本地调试）
    cd backend && uv run python -m apps.api.main
"""

from __future__ import annotations

import uvicorn
from fastapi import FastAPI

from enterprise_agent.application.api.app import create_app
from enterprise_agent.infrastructure.config.settings import Settings
from enterprise_agent.infrastructure.logging.setup import configure_logging


def build_app(settings: Settings | None = None) -> FastAPI:
    """构造应用实例（进程侧入口，供测试与自检调用）。

    :param settings: 进程配置覆盖；``None`` 时从环境变量读取。
    """
    return create_app(settings)


def main() -> None:
    """启动 API 进程。

    配置与日志在**启动前**完成初始化；lifespan 内部还会再初始化一次
    （幂等，不会叠加 Handler）。
    """
    settings = Settings()
    configure_logging(settings)
    uvicorn.run(
        "enterprise_agent.application.api.main:app",
        host=settings.host,
        port=settings.port,
        log_config=None,  # 日志由本项目的统一日志入口接管
        access_log=False,  # 访问日志由 AccessLogMiddleware 结构化输出
    )


if __name__ == "__main__":
    main()
