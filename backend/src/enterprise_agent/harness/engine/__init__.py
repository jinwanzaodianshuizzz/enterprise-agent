"""Agent Engine —— 编排一次执行。

**本包不 import ``langgraph``** —— Engine 只依赖 :class:`~..graph.contracts.GraphRunner`
窄接口，因此可以用假 Runner 独立测试，且图框架的变更不波及编排逻辑。
"""
