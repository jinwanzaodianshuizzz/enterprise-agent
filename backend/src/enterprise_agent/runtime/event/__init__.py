"""Runtime 层事件子包 —— ``runtime.agent_event``。

职责：执行过程中的事件流水，是 SSE 流式输出的数据来源。
事件是**只追加**的，因此该表**没有** ``updated_at``。

边界：只做数据映射；事件产生、发布与消费属 Runtime 层 Event Manager，
Agent 侧的事件语义由 Harness 决定。
"""
