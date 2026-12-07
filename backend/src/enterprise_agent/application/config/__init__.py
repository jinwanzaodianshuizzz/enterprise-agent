"""Application 层配置子包 —— 配置事实来源。

职责：承载 ``app.agent_config`` / ``app.config_revision`` / ``app.config_snapshot``
三张表的 ORM 映射，以及配置域的取值枚举（作用域、类型、状态）。

边界：配置**以 PostgreSQL 为事实来源**（CLAUDE.md §5.4）——
YAML 仅用于初始化默认配置，不是运行时配置的来源。
配置发布后生成不可变快照，运行中的 Task 不因后台配置修改而切换配置。

**读路径只读**（Phase 2.0e · EA-2E0-T01）——
本子包只提供配置快照的**只读**仓储；生产代码**一行不写**配置表
（ADR-0041 D2），写路径只在 ``scripts/seed_data.py``。
"""
