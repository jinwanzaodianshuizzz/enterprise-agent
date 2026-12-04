"""LangGraph Executor 与图构建。

固定主流程的**最小子集**：``START → load_context → generate → format_answer → END``。
节点的插入点唯一（见 :mod:`.builder`）。
"""
