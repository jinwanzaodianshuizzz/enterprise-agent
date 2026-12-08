"""Outbox 投递器（Phase 2.0b · 切片 B · EA-2B0-T05）。

**这个组件是什么** —— 把 ``runtime.outbox_event`` 里处于 ``PENDING`` 的事件
**可靠地**投进 RabbitMQ，并把结果**如实**标记回去（``PUBLISHED`` / ``FAILED``）。

**为什么需要它** —— Outbox Pattern 的后半段。业务写入与事件登记**同事务**
落库（切片 A 的 ``create_task`` 已做到），但「登记了」不等于「发出去了」。
中间这段路必须有**一个组件**负责，否则事件就躺在表里直到有人手动捞。

**三条纪律**（规格 §8、ADR-0034 D6）：

1. **抢占用行锁**（``FOR UPDATE SKIP LOCKED``）—— 多个投递器实例
   **各取各的**，互不重复。不用「认领列」：那要改表结构，
   而 ``SKIP LOCKED`` 已能给出同样的互斥（规格 §16.2）；
2. **投递与标记在同一个事务内** —— 「已发布」与「已标记」必须**同时**生效，
   否则会出现「标记了但没发」（**丢消息**）。代价是事务时长 = 投递耗时，
   且「发成功但事务回滚」会**重复投递** —— 这是 Outbox 的**至少一次**语义，
   由**消费端幂等**兜底（规格 §8.2）；
3. **投递器只 publish，不声明拓扑** —— 队列 / 交换机 / 死信由 **Worker**
   声明（规格 §11.1）。少一处拓扑所有权。

**事务边界由注入的会话作用域划定** —— 投递器**不调** ``begin`` /
``commit`` / ``rollback``（与三个 Manager、Checkpoint Coordinator 同一纪律）。
作用域由组合层用基础设施层的 ``transaction()`` 构造。

**退避重试**（Phase 2.0d · 切片 D · ADR-0045）—— 投递失败**不再永久丢失**：
失败的事件落 ``RETRYING`` + 写入「下次可领取时刻」，到期后由投递器重新捞起；
反复失败到上限才停在 ``FAILED`` 终态（保留 ``last_error`` 供人工排查）。
退避是**指数退避 + 封顶**：``base × 2^(已失败次数 - 1)``，封顶到 ``max``。

**本模块零 ``aio_pika`` import** —— 投递器只认 :class:`MessagePort`
（``runtime/ports/messaging_port.py``）。

**投递器是「哑中继」，不做契约校验** —— 它把 ``payload`` 列的内容原样
变成消息体发出去，**不解释**业务语义：

* **契约的校验点有两处** —— **生产端**（谁登记的事件，载荷必须是
  ``TaskDispatchMessage`` 的序列化结果）与**消费端**
  （``parse_task_dispatch``，不合契约即抛）。规格 §15.2 的 A1
  「缺字段 / 多字段 / 版本不匹配 → 明确失败」落在消费端那一处，
  已由 T01 覆盖；
* **为什么不在投递器校验** —— 那需要「事件类型 → 契约」的映射表，
  即规格 §16.2 明确**不做**的「消息注册表」；本切片只有一种消息，
  为它建一张只有一个条目的表是提前为假想场景付代价。
  载荷不合契约时，事件照样被投出去、消费端**明确失败**（NACK 进死信）
  —— 失败是**可见的**，不是静默吞掉。

**标识符一律英文** —— CLAUDE.md §6.1 规则九；注释与文档字符串仍为中文。
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from enterprise_agent.infrastructure.redaction import redact_connection_urls_in_text
from enterprise_agent.runtime.outbox.repository import OutboxEventRecord, OutboxRepository
from enterprise_agent.runtime.ports.messaging_port import MessagePort
from enterprise_agent.runtime.scopes import SessionScope

logger = logging.getLogger(__name__)

__all__ = ["OutboxPublisher", "OutboxRetryPolicy", "PublishOutcome"]


@dataclass(frozen=True)
class PublishOutcome:
    """一批投递的结果。

    :param claimed: 本批**抢占**到的事件数。
    :param published: 投递**成功**并已标记 ``PUBLISHED`` 的事件数。
    :param failed: 投递**失败**的事件数（**含**落 ``RETRYING`` 的退避重投
        与落 ``FAILED`` 终态的两种 —— 调用方要知道「这一批有几条没投出去」）。
    :param retrying: 其中**落 ``RETRYING``**（退避重投）的条数。
    :param exhausted: 其中**落 ``FAILED`` 终态**（已达重试上限）的条数。
    """

    claimed: int
    published: int
    failed: int
    retrying: int = 0
    exhausted: int = 0


@dataclass(frozen=True)
class OutboxRetryPolicy:
    """Outbox 投递的**退避策略**（Phase 2.0d · ADR-0045）。

    :param base_seconds: 退避基数（秒）—— 首次失败的退避时长。
    :param max_seconds: 退避封顶（秒）—— 指数增长的**上限**。
    :param max_attempts: 单条事件的最大投递次数 —— 达上限即停在 ``FAILED``。

    **为什么由组合层构造并注入** —— 这三个值是**部署形态**
    （配置项 ``EA_OUTBOX_*``），而投递器属 Runtime 层 —— Runtime 不读配置，
    配置只在组合层被解析成值再注入（与 ``batch_size`` / ``poll_interval``
    同一纪律）。
    """

    base_seconds: float
    max_seconds: float
    max_attempts: int

    def __post_init__(self) -> None:
        """校验参数 —— 非法策略在**构造期**就拒掉，不留到运行期。"""
        if self.base_seconds <= 0:
            raise ValueError("base_seconds 必须 > 0")
        if self.max_seconds <= 0:
            raise ValueError("max_seconds 必须 > 0")
        if self.max_seconds < self.base_seconds:
            raise ValueError("max_seconds 不得小于 base_seconds")
        if self.max_attempts < 1:
            raise ValueError("max_attempts 必须 ≥ 1")

    def backoff_seconds(self, *, failed_attempts: int) -> float:
        """算本次失败的退避时长（秒）。

        **指数退避 + 封顶** —— ``base × 2^(已失败次数 - 1)``，封顶到 ``max``。

        :param failed_attempts: **含本次**在内的累计失败次数（≥ 1）。
        :return: 退避时长（秒），已封顶。
        """
        if failed_attempts < 1:
            raise ValueError("failed_attempts 必须 ≥ 1")
        factor = float(2 ** (failed_attempts - 1))
        return min(self.base_seconds * factor, self.max_seconds)


class OutboxPublisher:
    """Outbox 投递器 —— 抢占 → 投递 → 标记。

    **依赖注入**：仓储可外部注入（默认自建）；消息端口与会话作用域
    **必须注入** —— 前者是投递通道，后者决定事务边界。
    生产代码不感知「仓储从哪来」「连接从哪来」。

    :param port: 消息端口 —— 投递通道。
    :param write_scope: **写会话作用域** —— 产出一个处于事务中的会话。
        事务边界由**注入方**（组合层用基础设施层的 ``transaction()``）划定；
        本类**不调** ``begin`` / ``commit`` / ``rollback``。
    :param outbox: Outbox 仓储；``None`` 时自建。
    :param batch_size: 单批最多投递多少条。
    :param poll_interval: 轮询间隔（秒）—— 一批投完后等这么久再投下一批。
    :param retry_policy: 退避策略 —— **必填**（不设默认值：
        避免「配置默认值」在两个地方各写一份而漂移）。
    """

    def __init__(
        self,
        *,
        port: MessagePort,
        write_scope: SessionScope,
        retry_policy: OutboxRetryPolicy,
        outbox: OutboxRepository | None = None,
        batch_size: int = 100,
        poll_interval: float = 1.0,
    ) -> None:
        """构造投递器（**不建立连接** —— 端口与仓储都由调用方持有）。"""
        if batch_size < 1:
            raise ValueError("batch_size 必须 ≥ 1")
        if poll_interval <= 0:
            raise ValueError("poll_interval 必须 > 0")

        self._port = port
        self._write_scope = write_scope
        self._outbox = outbox if outbox is not None else OutboxRepository()
        self._batch_size = batch_size
        self._poll_interval = poll_interval
        self._retry_policy = retry_policy

    # -- 单批 ------------------------------------------------------------------

    async def publish_batch(self) -> PublishOutcome:
        """抢占一批事件并逐条投递、标记。

        **整个批次在一个事务里** —— 抢占（行锁）、投递、标记共用一次提交。
        代价是事务时长等于投递耗时；收益是「已发布」与「已标记」同时生效，
        不会留下「标记了但没发」的丢消息窗口（规格 §8.2）。

        **一条失败不拖垮整批** —— 单条投递失败即按上限分流标记
        （``RETRYING`` 或 ``FAILED``，``publish_attempt + 1``）并继续处理下一条，
        **不重抛**。批次级的真异常（数据库故障）照常向上抛。

        :return: 本批的投递结果。
        """
        async with self._write_scope() as session:
            events = await self._outbox.claim_pending(session, limit=self._batch_size)
            published = 0
            failed = 0
            retrying = 0
            exhausted = 0

            for event in events:
                try:
                    await self._port.publish(
                        event.routing_key,
                        _message_body(event.payload),
                        message_type=event.event_type,
                    )
                except Exception as exc:  # 单条失败不拖垮整批 —— 刻意宽泛捕获
                    failed += 1
                    if await self._mark_failure(session, event, exc):
                        retrying += 1
                    else:
                        exhausted += 1
                    logger.warning(
                        "Outbox 事件投递失败：event_id=%s routing_key=%s 错误=%s",
                        event.id,
                        event.routing_key,
                        type(exc).__name__,
                    )
                    continue

                published += 1
                marked = await self._outbox.mark_published(
                    session, event.id, published_at=datetime.now(UTC)
                )
                if not marked:
                    # **理论上不可能** —— 行锁在本事务内，状态仍是 ``PENDING``
                    # 或 ``RETRYING``。
                    # 万一发生（事件被删 / 状态被改），这条事件会**留在原状态**
                    # 并被重新投递 —— 至少一次语义下这是可接受的，
                    # 但必须**留下痕迹**，不能悄悄过去。
                    logger.warning(
                        "Outbox 事件标记失败（发布已成功）：event_id=%s", event.id
                    )

            return PublishOutcome(
                claimed=len(events),
                published=published,
                failed=failed,
                retrying=retrying,
                exhausted=exhausted,
            )

    async def _mark_failure(
        self, session: AsyncSession, event: OutboxEventRecord, exc: Exception
    ) -> bool:
        """标记一次投递失败 —— **按上限分流**。

        **两条路径**（规格 §9.3）：

        * **未达上限** ⇒ 落 ``RETRYING`` + 写入「下次可领取时刻」
          （退避时长 = ``base × 2^(已失败次数 - 1)``，封顶到 ``max``）；
        * **已达上限** ⇒ 落 ``FAILED`` **终态**，保留 ``last_error``，
          **不再自动重投**。

        **为什么上限在这里判、仓储只管写** —— 上限是**投递策略**（要配置），
        而仓储是**数据访问**（不该知道配置）。两者的边界在此处。

        :return: ``True`` = 落 ``RETRYING``（将重投）；``False`` = 落 ``FAILED`` 终态。
        """
        error = _error_summary(exc)
        attempts = event.publish_attempt + 1
        if attempts >= self._retry_policy.max_attempts:
            await self._outbox.mark_failed(session, event.id, last_error=error)
            return False

        backoff = self._retry_policy.backoff_seconds(failed_attempts=attempts)
        await self._outbox.mark_retry(
            session,
            event.id,
            last_error=error,
            next_attempt_at=datetime.now(UTC) + timedelta(seconds=backoff),
        )
        return True

    # -- 轮询 ------------------------------------------------------------------

    async def run(self, *, stop: asyncio.Event | None = None) -> None:
        """轮询投递 —— 直到 ``stop`` 被置位。

        **批次级异常不终止循环** —— 数据库瞬时故障不该让投递器永久停摆；
        异常被记进日志，下一轮继续。**这不等于吞异常**：每轮都留下
        ``logger.exception`` 的现场。

        **只在「没抢到事件」时等待**（规格 §8.2 的伪码节奏）——
        抢到了就**立刻**投下一批：积压时每批之间插一个轮询间隔，
        投递吞吐会被 ``batch_size / poll_interval`` 死死限制住
        （默认 100 条 / 1 秒 = 100 条每秒，且与队列处理能力无关）。
        队列空转时的等待才需要「别把数据库问得太频繁」。

        :param stop: 停止信号；``None`` 表示**永不主动停止**
            （由调用方取消本协程来终止）。
        """
        while stop is None or not stop.is_set():
            try:
                outcome = await self.publish_batch()
            except Exception:
                # **失败也算「这一轮没活干」** —— 立刻重试会打爆数据库，
                # 等一个间隔再试。
                logger.exception("Outbox 投递批次失败（已记录，下一轮继续）")
                await self._wait_next_round(stop)
                continue

            if outcome.claimed:
                logger.info(
                    "Outbox 投递批次完成：抢占=%s 成功=%s 失败=%s",
                    outcome.claimed,
                    outcome.published,
                    outcome.failed,
                )
                continue

            await self._wait_next_round(stop)

    async def _wait_next_round(self, stop: asyncio.Event | None) -> None:
        """等一个轮询间隔 —— ``stop`` 被置位时**立即**返回。

        :param stop: 停止信号；``None`` 时就是单纯睡一会儿。
        """
        if stop is None:
            await asyncio.sleep(self._poll_interval)
            return
        try:
            await asyncio.wait_for(stop.wait(), timeout=self._poll_interval)
        except TimeoutError:
            return


def _message_body(payload: dict[str, Any] | str) -> str:
    """把 ``outbox_event.payload`` 变成消息体文本。

    **两种形态都支持** —— 契约的序列化文本（``model_dump_json()`` 的结果）
    是**正规形态**；裸 dict 是 ``OutboxRepository.append`` 允许的另一形态
    （列是 JSONB，两者都装得下）。裸 dict 在这里
    **序列化成 JSON 文本**，而不是原样 ``str()`` 过去 ——
    ``str(dict)`` 产出的是 Python 字面量（单引号），不是合法 JSON。

    :param payload: 事件载荷。
    :return: 消息体文本。
    """
    if isinstance(payload, str):
        return payload
    return json.dumps(payload, ensure_ascii=False)


def _error_summary(exc: Exception) -> str:
    """把异常压成一条**可落库**的诊断文本。

    **只脱敏，不截断** —— 异常文本里夹带的连接串一律换成脱敏形态
    （``redact_connection_urls_in_text``）；连接串带明文口令，
    而这一列会进数据库、进运维看板（CLAUDE.md §4 红线 11 / 14）。

    **为什么不截断** —— ``last_error`` 列是 ``text``（无长度上限），
    而截断会**丢掉真正的根因**（异常消息的后半段往往才是关键）。
    诊断信息宁可完整留着。

    **为什么脱敏在脱敏模块里做** —— 「连接串长什么样」是**协议事实**，
    调用方不该为此在业务模块里各写一份正则（协议一变就到处要改）。

    :param exc: 投递失败的异常。
    :return: 诊断摘要。
    """
    return redact_connection_urls_in_text(f"{type(exc).__name__}: {exc}")
