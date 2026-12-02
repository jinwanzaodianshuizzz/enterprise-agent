"""端到端测试层（``e2e``）。

完整业务链路：API → Worker → Graph → 外部依赖 → SSE。
断言**链路视角**的结果，中间态断言下沉到 ``integration``。
"""
