"""连接串格式转换。

数据库测试的连接串有两种形态：

* **libpq conninfo 串**（``user=... password=... dbname=...``）——
  ``psycopg`` 惯用格式，本套件的夹具产出这种；
* **URL 串**（``postgresql://user:pass@host:port/db``）——
  SQLAlchemy 只认这种。

本模块提供两者的单向转换，避免各测试模块各自拼字符串。
"""

from __future__ import annotations

from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import URL


def to_url_dsn(conninfo: str) -> str:
    """把 libpq conninfo 串转成 URL 形式连接串。

    口令等特殊字符由 SQLAlchemy 的 :meth:`URL.render_as_string` 做百分号编码，
    不会拼出非法 URL。

    :param conninfo: libpq conninfo 串。
    :return: URL 形式连接串（协议头固定为 ``postgresql://``）。
    """
    info = conninfo_to_dict(conninfo)
    端口 = info.get("port")
    return URL.create(
        drivername="postgresql",
        username=str(info.get("user") or ""),
        password=str(info.get("password") or ""),
        host=str(info.get("host") or ""),
        port=int(端口) if 端口 else None,
        database=str(info.get("dbname") or ""),
    ).render_as_string(hide_password=False)


__all__ = ["to_url_dsn"]
