"""``Idempotency-Key`` 请求头的解析件（Phase 2.0e · EA-2E0-T03 · 规格 §8）。

**这个模块解决什么** —— 把「客户端给的幂等键」从 HTTP 头里**解出来**，
让 Task 创建端点能把重复提交**收敛成同一个 Task**。

**契约来源** —— [ADR-0038](../../../docs/adr/0038-task-idempotency-key-source.md)
D1 ~ D5：载体是请求头、**客户端生成**、格式为合法 UUID、限长 64 字符、
缺失不去重、非法即 400。

**为什么不做成 FastAPI 依赖** —— 依赖注入会把值「注入进路由函数签名」，
形式上仍是显式参数，但**一旦将来有第二个需要幂等键的端点**，
就容易被人顺手塞进 ``ExecutionContext``，纪律容易破
（``CLAUDE.md`` §5.9 把 ``ExecutionContext`` 的字段集**显式固定**了）。

**为什么不在 ``runtime/task/``** —— HTTP 头解析属**接入层**，
Runtime 不该认识 HTTP。

**绝不内容派生**（ADR-0038 D1）—— 幂等键是客户端给的 UUID，
服务端**不**拿 ``query`` 的哈希当键：那会让「同一句话的两次合法提交」
被误判为重复。

**不进上下文** —— 幂等键既不写入 ``ExecutionContext``，
也不写入 ``RequestContext``；它沿调用链**显式参数**下传。
"""

from __future__ import annotations

import uuid

from enterprise_agent.application.api.exceptions import ValidationError

__all__ = ["MAX_IDEMPOTENCY_KEY_LENGTH", "parse_idempotency_key"]

#: 幂等键的**长度上限**（ADR-0038 D4）。
#:
#: **固定常量而非配置项** —— 它是「消息契约」的一部分，
#: 与「部署形态」无关；可配置会让不同部署对同一个键有不同解释。
MAX_IDEMPOTENCY_KEY_LENGTH = 64


def parse_idempotency_key(raw: str | None) -> uuid.UUID | None:
    """从 ``Idempotency-Key`` 请求头解析幂等键。

    | 输入 | 结果 |
    |---|---|
    | ``None`` / 空串 / 纯空白 | ``None``（**不去重**） |
    | 合法 UUID（≤64 字符） | ``uuid.UUID`` |
    | 非法格式 | 抛 :class:`ValidationError`（→ **400**） |
    | 长度 > 64 | 抛 :class:`ValidationError`（→ **400**） |

    :param raw: 请求头原始值 —— ``None`` 表示未携带。
    :return: 解析出的幂等键；缺失或空白时返回 ``None``。
    :raises ValidationError: 键**存在**但格式非法或超长。
    """
    if raw is None:
        return None
    # **先裁空白再判空** —— 纯空白视为「未携带」（不去重）。
    value = raw.strip()
    if not value:
        return None

    # **长度先判** —— 超长的键无论格式如何都是非法输入；
    # 先判长度可以让「超长且格式非法」的诊断稳定落在同一条理由上。
    if len(value) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise _invalid(reason="invalid_idempotency_key")

    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        # **不把原值写进 details** —— 请求头值属于客户端输入，
        # 原样回显等于把不可信内容写进诊断信息（CLAUDE.md §4 红线 14）。
        raise _invalid(reason="invalid_idempotency_key") from exc


def _invalid(*, reason: str) -> ValidationError:
    """构造「幂等键非法」的校验异常。

    :param reason: 稳定的诊断理由。
    :return: 对应的异常实例（尚未抛出）。
    """
    return ValidationError(
        "Idempotency-Key 请求头格式不合法",
        details={"reason": reason},
    )
