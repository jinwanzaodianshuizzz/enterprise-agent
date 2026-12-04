"""内置的最小 system prompt。

（Phase 1.0 · EA-1000-T10 · 规格 §10.1）

**最小**是刻意的 —— 本阶段没有 Prompt 模板管理（属 Phase 6 配置中心，
``app.prompt_template`` 表），也不做上下文构建 / 压缩（Phase 3）。
一个够用的默认提示词 + **可注入覆盖**，比一套半成品的提示词工程更诚实。

**不记录完整提示词** —— 日志纪律见规格 §12.4（提示词可能含敏感业务内容）。
"""

from __future__ import annotations

#: 内置的默认 system prompt。
DEFAULT_SYSTEM_PROMPT = (
    "你是企业内部员工及外部企业客户的通用智能助手。"
    "请基于给定的资料准确、简洁地回答问题；"
    "不确定时明确说明，不要编造。"
)


__all__ = ["DEFAULT_SYSTEM_PROMPT"]
