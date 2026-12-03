"""Runtime 层 Checkpoint 子包 —— ``runtime.execution_checkpoint_ref``。

职责：记录 **Run 与 Checkpoint 的关联信息及执行元数据**，
**不重复保存 Graph State**（CLAUDE.md §5.3）。

边界：只做数据映射；引用维护、查询与恢复协调属 Runtime 层
Checkpoint Coordinator，Worker 不直接操作本表。
"""
