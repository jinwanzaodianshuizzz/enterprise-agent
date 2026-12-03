"""Application 层配置子包 —— 配置事实来源。

职责：承载 ``app.agent_config`` / ``app.config_revision`` / ``app.config_snapshot``
三张表的 ORM 映射，以及配置域的取值枚举（作用域、类型、状态）。

边界：配置**以 PostgreSQL 为事实来源**（CLAUDE.md §5.4）——
YAML 仅用于初始化默认配置，不是运行时配置的来源。
配置发布后生成不可变快照，运行中的 Task 不因后台配置修改而切换配置。
"""
