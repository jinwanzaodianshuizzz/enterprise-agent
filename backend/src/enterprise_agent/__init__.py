"""Enterprise Agent V2.0 后端核心包。

固定单 Agent 架构：系统只有一个 Enterprise Agent，由配置驱动其运行行为，
不提供 Agent 创建、注册、编排、管理能力。

本包按五层架构划分，依赖方向自上而下，禁止跨层访问内部实现：

- ``application``    —— Application Layer：所有外部请求接入
- ``harness``        —— Agent Harness Layer：智能执行
- ``runtime``        —— Agent Runtime Layer：可靠运行
- ``integration``    —— Integration Layer：屏蔽外部协议与 SDK 差异
- ``infrastructure`` —— Infrastructure Layer：基础设施访问
- ``shared``         —— 真正跨层通用的基础类型

架构基线见仓库根目录 ``Enterprise Agent V2.0 架构与实现设计文档.md``。
"""
