"""3.5 Sequence 测试：``runtime.fencing_token_seq`` 全局序列。

按 ADR-0015 三 / ADR-0019 四：``runtime.worker_lease.fencing_token`` 由
**PostgreSQL 全局序列**分配 —— 全局单调递增、分配时无读-改-写竞争。

校验内容：

* 序列存在、类型为 ``bigint``、位于 ``runtime`` Schema；
* 序列不是任何表列的「自有序列」（即全局序列，而不是 per-table 自增）；
* 连续取值严格递增；
* 并发取值不产生重复值。
"""

from __future__ import annotations

import itertools
import threading
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from . import catalog

pytestmark = [pytest.mark.integration, pytest.mark.database]

SEQUENCE_NAME = "fencing_token_seq"
SEQUENCE_SCHEMA = "runtime"
WORKERS = 16
SAMPLES_PER_WORKER = 20


def test_序列存在且类型为bigint(conn: psycopg.Connection) -> None:
    """全局序列必须存在，且值类型为 bigint（与 fencing_token 列类型一致）。"""
    sequences = {(seq.schema, seq.name): seq for seq in catalog.list_sequences(conn)}
    assert (SEQUENCE_SCHEMA, SEQUENCE_NAME) in sequences, (
        f"缺少序列 {SEQUENCE_SCHEMA}.{SEQUENCE_NAME}；实际存在：{sorted(sequences)}"
    )
    assert sequences[(SEQUENCE_SCHEMA, SEQUENCE_NAME)].data_type == "bigint"


def test_序列是全局序列而非表列自有序列(conn: psycopg.Connection) -> None:
    """全局序列不被任何表列拥有（不是 per-table 自增，ADR-0015 三）。"""
    rows = conn.execute(
        """
        SELECT d.refobjid::regclass::text
        FROM pg_depend d
        JOIN pg_class s ON s.oid = d.objid
        JOIN pg_namespace n ON n.oid = s.relnamespace
        WHERE d.deptype = 'a'
          AND s.relkind = 'S'
          AND n.nspname = %s AND s.relname = %s
        """,
        (SEQUENCE_SCHEMA, SEQUENCE_NAME),
    ).fetchall()
    assert rows == [], f"{SEQUENCE_SCHEMA}.{SEQUENCE_NAME} 不应被表列拥有"


def test_序列可被全局使用(conn: psycopg.Connection) -> None:
    """序列可在任意会话中取用（不带表限定）。"""
    value = catalog.fetch_scalar(conn, "SELECT nextval('runtime.fencing_token_seq')")
    assert isinstance(value, int)


def test_连续取值严格递增(conn: psycopg.Connection) -> None:
    """单调递增 —— 失效 Worker 与新 Worker 靠比较 token 裁决（基线 §9.5）。"""
    values = [
        catalog.fetch_scalar(conn, "SELECT nextval('runtime.fencing_token_seq')") for _ in range(50)
    ]
    assert all(later > earlier for earlier, later in itertools.pairwise(values))
    assert len(set(values)) == len(values)


def test_并发取值不重复(database_url: str) -> None:
    """多连接并发取号：不得产生重复值（序列分配无竞争）。"""
    barrier = threading.Barrier(WORKERS)
    results: list[list[int]] = [[] for _ in range(WORKERS)]

    def worker(index: int) -> None:
        with psycopg.connect(database_url, autocommit=True) as connection:
            barrier.wait()
            for _ in range(SAMPLES_PER_WORKER):
                results[index].append(
                    catalog.fetch_scalar(connection, "SELECT nextval('runtime.fencing_token_seq')")
                )

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(worker, range(WORKERS)))

    values = [value for batch in results for value in batch]
    assert len(values) == WORKERS * SAMPLES_PER_WORKER
    assert len(set(values)) == len(values), "并发取号出现了重复值"


def test_fencing_token列类型与序列一致(conn: psycopg.Connection) -> None:
    """``runtime.worker_lease.fencing_token`` 为 bigint，可直接承接序列取值。"""
    columns = {
        column.name: column
        for column in catalog.list_columns(conn)
        if column.table == "runtime.worker_lease"
    }
    assert columns["fencing_token"].type_text == "bigint"
