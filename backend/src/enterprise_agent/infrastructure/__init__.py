"""Infrastructure Layer —— 基础设施访问。

职责：PostgreSQL、Redis、RabbitMQ、Milvus、MinIO / S3、Langfuse 等基础设施的
具体接入实现。

约束：本层只做基础设施访问，不承载业务规则。业务语义由上层负责。

Schema 划分：``iam`` / ``app`` / ``runtime`` / ``approval`` / ``knowledge``。
PostgreSQL 是 Runtime 状态的事实来源；Redis 仅用于缓存、Pub/Sub、限流、加速锁，
不得作为任务、审批、消息历史和 Checkpoint 的唯一持久化存储。

数据库变更通过版本化 SQL 脚本管理，不使用 ``create_all`` 修改已有表结构。
"""
