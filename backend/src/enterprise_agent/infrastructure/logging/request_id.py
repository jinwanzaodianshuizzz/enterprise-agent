"""日志与 Request ID 的自动关联（Phase 0.5E-01 · EA-05E01-T03）。

**为什么需要**：``request_id`` 原本只活在 HTTP 接入层 —— 业务代码想给自己的
日志带上请求标识，必须在每个调用点手工读取上下文并拼接，既啰嗦又容易漏。
本模块让**任意层级**的日志记录自动带上 ``request_id``：业务代码只写
``logger.info("...")`` 即可。

**为什么用 ``logging.Filter``**：``logging.setLogRecordFactory`` 会给每条
record **强制**写 ``request_id`` 属性，与工程内既有的 ``extra={"request_id": ...}``
用法冲突并抛 ``KeyError``（规格 D11，已实测证伪）。Filter 运行在 record
创建之后，只在字段**缺失**时补写，与 ``extra=`` 共存安全。

**为什么放基础设施层**：它读取的是 ``shared/`` 里的请求上下文 ——
基础设施层 → ``shared/`` 是合法的下行依赖；若把它放到接入层，
基础设施层就要反向依赖接入层（规格 D7）。
"""

from __future__ import annotations

import logging

from enterprise_agent.shared.request_context import current_request_id

__all__ = ["RequestIdFilter"]


class RequestIdFilter(logging.Filter):
    """在日志记录**缺失** ``request_id`` 时补写当前请求上下文的值。

    三条规则（规格 D11 / D15 / A9）：

    * **上下文存在且记录没有该字段** → 补写上下文里的 ``request_id``；
    * **记录已自带该字段**（既有 ``extra=`` 用法）→ **不覆盖**
      —— 显式值优先；
    * **上下文不存在**（进程启动 / 关闭期）→ **不写该字段**
      —— 不写空值，避免检索结果里出现一片空字段。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """按需补写 ``request_id``；始终放行记录（不丢弃日志）。"""
        if hasattr(record, "request_id"):
            return True

        request_id = current_request_id()
        if request_id is None:
            return True

        record.request_id = request_id
        return True
