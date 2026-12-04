"""Harness 层的内置文案常量。

（Phase 1.0 · EA-1000-T10 · 规格 §10.1）

**唯一一份定义** —— system prompt 与答复兜底文案各只有一处常量：

* ``DEFAULT_SYSTEM_PROMPT`` —— 装配层注入给 ``build_state_graph`` 的
  **构图期默认值**（节点构造时拿到，见 ``harness/graph/nodes.py``）。
* ``DEFAULT_FALLBACK_ANSWER`` —— ``final_answer`` 缺失 / 为空时的兜底文案。
  图节点（``format_answer``）与 Agent Engine（结果转换）**共用**它 ——
  两处各写一份字面量，任一侧改动即静默漂移。

**本模块是叶子模块**（**零 import**）—— 因此 ``harness/graph/`` 与
``harness/engine/`` 两侧都可依赖它，既不形成包间循环，也不把
LangGraph / LangChain 拖进任何一侧。

**不记录完整提示词** —— 日志纪律见规格 §12.4（提示词可能含敏感业务内容）。
"""

from __future__ import annotations

#: 内置的默认 system prompt。
DEFAULT_SYSTEM_PROMPT = (
    "你是企业内部员工及外部企业客户的通用智能助手。"
    "请基于给定的资料准确、简洁地回答问题；"
    "不确定时明确说明，不要编造。"
)

#: ``final_answer`` 缺失 / 为空时的兜底文案。
#:
#: **为什么需要兜底**：图正常结束但答复为空是**不应该发生**的
#: （``format_answer`` 节点保证非空）。若真发生，返回一个固定的兜底文案
#: 好过返回空串 —— 空答复会让下游（前端、SDK）无法区分「模型没话说」
#: 与「执行有 bug」（规格 §10.5 第 4 步）。
DEFAULT_FALLBACK_ANSWER = "（本次执行未产出有效答复）"


__all__ = ["DEFAULT_FALLBACK_ANSWER", "DEFAULT_SYSTEM_PROMPT"]
