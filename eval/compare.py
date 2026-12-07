"""比较两条查询的结果集。执行结果是主指标，SQL 文本一致是辅指标。"""

from __future__ import annotations

import math
from datetime import date, datetime
from decimal import Decimal
from typing import Optional


def results_match(gold: dict, predicted: dict, order_sensitive: bool = False, tolerance: float = 1e-6) -> bool:
    """列名一致时按列名对齐，否则按位置。默认忽略行序。"""
    gold_rows = _project(gold, tolerance)
    predicted_rows = _project(predicted, tolerance)
    if gold_rows is None or predicted_rows is None:
        return False
    if len(gold_rows) != len(predicted_rows):
        return False
    if order_sensitive:
        return _rows_equal(gold_rows, predicted_rows, tolerance)
    gold_sorted = sorted(gold_rows, key=_sort_key)
    predicted_sorted = sorted(predicted_rows, key=_sort_key)
    return _rows_equal(gold_sorted, predicted_sorted, tolerance)


def sql_exact_match(gold_sql: str, predicted_sql: str) -> bool:
    return normalize_sql(gold_sql) == normalize_sql(predicted_sql)


def normalize_sql(sql: str) -> str:
    """去掉空白差异和结尾分号。引号里的内容保持原样。"""
    text = (sql or "").strip().rstrip(";").strip()
    parts = []
    index = 0
    quote = ""
    while index < len(text):
        char = text[index]
        if quote:
            parts.append(char)
            if char == quote and text[index - 1] != "\\":
                quote = ""
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            parts.append(char)
            index += 1
            continue
        if char.isspace():
            if parts and parts[-1] != " ":
                parts.append(" ")
            index += 1
            continue
        parts.append(char.lower())
        index += 1
    return "".join(parts).strip()


def _project(result: dict, tolerance: float):
    columns = [str(column) for column in (result.get("cols") or [])]
    rows = [list(row) if isinstance(row, (list, tuple)) else [row] for row in (result.get("rows") or [])]
    if columns:
        order = sorted(range(len(columns)), key=lambda item: columns[item].lower())
        projected = []
        for row in rows:
            projected.append(tuple(_cell(row[item] if item < len(row) else None, tolerance) for item in order))
        return projected
    return [tuple(_cell(value, tolerance) for value in row) for row in rows]


def _rows_equal(left: list, right: list, tolerance: float) -> bool:
    if len(left) != len(right):
        return False
    return all(_tuple_equal(a, b, tolerance) for a, b in zip(left, right))


def _tuple_equal(left: tuple, right: tuple, tolerance: float) -> bool:
    if len(left) != len(right):
        return False
    return all(_cell_equal(a, b, tolerance) for a, b in zip(left, right))


def _cell(value, tolerance: float):
    if value is None:
        return ("null", None)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, datetime):
        if value.hour == value.minute == value.second == value.microsecond == 0:
            return ("date", value.strftime("%Y-%m-%d"))
        return ("text", value.isoformat(sep=" "))
    if isinstance(value, date):
        return ("date", value.strftime("%Y-%m-%d"))
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if math.isnan(number) or math.isinf(number):
            return ("text", str(value))
        return ("num", number)
    text = str(value).strip()
    return ("text", text)


def _cell_equal(left, right, tolerance: float) -> bool:
    if left[0] == "num" and right[0] == "num":
        scale = max(1.0, abs(left[1]), abs(right[1]))
        return abs(left[1] - right[1]) <= tolerance * scale
    return left == right


def _sort_key(row: tuple):
    return tuple("" if item[1] is None else str(item[1]) for item in row)
