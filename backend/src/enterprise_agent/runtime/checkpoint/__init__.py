"""Runtime 层 Checkpoint 子包 —— ``runtime.execution_checkpoint_ref``。

职责：记录 **Run 与 Checkpoint 的关联信息及执行元数据**，
**不重复保存 Graph State**（CLAUDE.md §5.3）。

边界：本包含**数据映射**（``models.py`` / ``repository.py``）与**受控入口**
（``coordinator.py`` —— 引用维护与查询）；恢复协调属切片 C，Worker 不直接
操作本表。
"""
