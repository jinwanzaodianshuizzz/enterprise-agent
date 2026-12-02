"""ASGI 应用对象入口。

供 ASGI 服务器加载：

.. code-block:: bash

    uvicorn enterprise_agent.application.api.main:app --host 0.0.0.0 --port 8000

本模块**只做一件事**：构造应用对象。进程级装配（配置、日志、启动服务器）
在 ``backend/apps/api/main.py``（组合层）完成。
"""

from enterprise_agent.application.api.app import create_app

#: ASGI 应用对象 —— uvicorn / gunicorn 的加载目标。
app = create_app()

__all__ = ["app"]
