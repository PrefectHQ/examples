"""Custom operators kept in plugins/, imported by DAGs as `from shop_operators import ...`.

Airflow puts plugins/ on sys.path, so teams often keep operators here without
registering an AirflowPlugin.
"""
from __future__ import annotations

import duckdb
from airflow.hooks.base import BaseHook
from airflow.models import BaseOperator, Connection, Variable
from airflow.utils.session import provide_session


class OrderCountOperator(BaseOperator):
    """Count rows in a DuckDB table, optionally filtered by a templated WHERE clause."""

    template_fields = ("table", "where")
    ui_color = "#e8f1fb"

    def __init__(self, *, table: str, where: str | None = None, conn_id: str = "warehouse_duckdb", **kwargs):
        super().__init__(**kwargs)
        self.table = table
        self.where = where
        self.conn_id = conn_id

    def execute(self, context):
        path = BaseHook.get_connection(self.conn_id).host
        sql = f"SELECT count(*) FROM {self.table}" + (f" WHERE {self.where}" if self.where else "")
        with duckdb.connect(path, read_only=True) as con:
            n = con.execute(sql).fetchone()[0]
        self.log.info("%s -> %s rows", sql, n)
        return n


class MetadataConfigOperator(BaseOperator):
    """Read a Variable and a Connection straight from the metadata DB.

    Older estates do this to read many settings in one query, or to read a
    Connection field the hook API doesn't expose.
    """

    def __init__(self, *, variable_key: str, conn_id: str, **kwargs):
        super().__init__(**kwargs)
        self.variable_key = variable_key
        self.conn_id = conn_id

    @provide_session
    def execute(self, context, session=None):
        var = session.query(Variable).filter(Variable.key == self.variable_key).one()
        conn = session.query(Connection).filter(Connection.conn_id == self.conn_id).one()
        config = {"variable": var.val, "conn_type": conn.conn_type, "conn_host": conn.host}
        self.log.info("config from metadata DB: %s", config)
        return config
