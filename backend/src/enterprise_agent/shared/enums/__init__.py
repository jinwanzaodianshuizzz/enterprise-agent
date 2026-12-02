"""跨层通用枚举。

只放**确实被两层以上共同使用**的基础枚举（``CLAUDE.md`` §5.9）。
层专属枚举留在各自层内，不上浮到本目录。
"""

from __future__ import annotations

from enum import StrEnum


class ErrorCategory(StrEnum):
    """统一错误分类（``CLAUDE.md`` §5.6）。

    该分类同时用于两个契约，但**数据结构互不相同**：

    * 工具调用契约 ``ToolResult`` / ``ToolError`` —— 面向 Agent；
    * HTTP 接入层错误信封 —— 面向前端与外部调用方（ADR-0020 D2）。

    两者共用分类枚举，便于跨入口做统一的错误归类与统计。
    """

    VALIDATION_ERROR = "VALIDATION_ERROR"
    AUTHENTICATION_ERROR = "AUTHENTICATION_ERROR"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"
    RATE_LIMITED = "RATE_LIMITED"
    TIMEOUT = "TIMEOUT"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"
