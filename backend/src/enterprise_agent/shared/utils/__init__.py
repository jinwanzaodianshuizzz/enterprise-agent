"""跨层通用工具函数。

只放**确实被两层以上共同使用**的纯工具（``CLAUDE.md`` §5.9）。
与外部系统打交道的适配器一律留在 Integration Layer，不上浮到本目录。
"""

from enterprise_agent.shared.utils.ids import new_uuid7

__all__ = ["new_uuid7"]
