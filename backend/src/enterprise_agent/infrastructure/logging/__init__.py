"""统一日志初始化（Infrastructure Layer）。

见 :mod:`enterprise_agent.infrastructure.logging.setup`。
"""

from enterprise_agent.infrastructure.logging.setup import (
    JsonFormatter,
    TextFormatter,
    configure_logging,
)

__all__ = ["JsonFormatter", "TextFormatter", "configure_logging"]
