"""Application 层 IAM 子包 —— 租户与用户。

职责：承载 ``iam.tenant`` / ``iam.user`` 两张表的 ORM 映射与身份相关的
基础枚举（租户状态、认证来源、用户状态）。

边界：只做**数据映射**，不做登录认证、Token 签发、权限判定 ——
认证与授权流程属 Application 层 Service（Phase 0.5C 后续 Ticket）。

IAM 身份是整个系统的可信来源：``tenant_id`` / ``user_id`` 由服务端注入，
不可由前端或 LLM 自行提供（CLAUDE.md §4.6）。
"""
