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

# Require identical formatting on both bounds. Different date formats can
# compare differently even if the two timestamps coincide.
_FORMAT = r'(?:\|\s*(?:ds|ts)(?:_nodash)?|\.isoformat\(\)|\.strftime\("[^"\r\n]+"\))'
_IDENTIFIER = r'(?:[\w$]+|"[\w$]+")'

# Match an explicit half-open interval on the same column. Ignore SQL
# comments and quoted text outside the predicate. The lower group selects
# either ">= start AND < end" or the equivalent "< end AND >= start".
_WINDOW = re.compile(
    r"""--[^\n]*|/\*[\s\S]*?\*/|'(?:''|[^'])*'|"(?:""|[^"])*"|\$\$[\s\S]*?\$\$|"""
    r"(?i:\b(?:WHERE|AND|ON))\s+\(?\s*"
    rf"(?P<column>(?:{_IDENTIFIER}\.)?{_IDENTIFIER})\s*(?:(?P<lower>>=)|<)\s*"
    r"'(?P<first>{{)\s*data_interval_(?(lower)start|end)\s*"
    rf"(?P<filter>{_FORMAT})?\s*"
    r"}}'\s+(?i:AND)\s+(?P=column)\s*(?(lower)<|>=)\s*"
    r"'(?P<second>{{)\s*data_interval_(?(lower)end|start)\s*(?(filter)(?P=filter))\s*}}'"
    r"\s*(?=$|[);]|(?i:AND|OR|GROUP|ORDER|LIMIT|HAVING|UNION)\b)"
)


def windows(sql, start=1):
    for match in _WINDOW.finditer(sql):
        if match["column"]:
            line = start + sql.count("\n", 0, match.start("first"))
            end = start + sql.count("\n", 0, match.start("second"))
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
