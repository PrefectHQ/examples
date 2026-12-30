"""Recognize literal SQL ranges that collapse under a point-in-time schedule."""

import ast
import re

OPERATORS = {
    "airflow.providers.common.sql.operators.sql.SQLExecuteQueryOperator",
    "airflow.providers.postgres.operators.postgres.PostgresOperator",
    "airflow.providers.mysql.operators.mysql.MySqlOperator",
    "airflow.operators.postgres_operator.PostgresOperator",
    "airflow.operators.mysql_operator.MySqlOperator",
}

# Match an explicit half-open interval on the same column. Ignore comments
# and string literals, except for the two Jinja expressions in the predicate.
_WINDOW = re.compile(
    r"--[^\n]*|/\*[\s\S]*?\*/|'(?:''|[^'])*'|"
    r"(?i:\b(?:WHERE|AND|ON))\s+\(?\s*"
    r"(?P<column>(?:[\w$]+\.)?[\w$]+)\s*>=\s*"
    r"'(?P<start>{{)\s*data_interval_start\s*(?P<filter>\|\s*(?:ds|ts)(?:_nodash)?)?\s*}}'"
    r"\s+(?i:AND)\s+(?P=column)\s*<\s*"
    r"'(?P<end>{{)\s*data_interval_end\s*(?(filter)(?P=filter))\s*}}'"
    r"\s*(?=$|[);]|(?i:AND|OR|GROUP|ORDER|LIMIT|HAVING|UNION)\b)"
)


def windows(sql, start=1):
    for match in _WINDOW.finditer(sql):
        if match["column"]:
            line = start + sql.count("\n", 0, match.start("start"))
            end = start + sql.count("\n", 0, match.start("end"))
            yield line, end


def query(call):
    for kw in call.keywords:
        if (
            kw.arg == "sql"
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ):
            return kw.value
    return None
