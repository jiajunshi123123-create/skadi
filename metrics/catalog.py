"""加载、校验指标定义，并把简单问题编译成 SQL。"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

import yaml

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RANGE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*(?:到|至)\s*(\d{4}-\d{2}-\d{2})")
_SINGLE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_MONTH = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月")
_FILLERS = ("是多少", "有多少", "多少", "查询", "帮我看", "帮我", "看一下", "一下", "合计", "总共", "汇总", "的", "吗", "呢", "？", "?", "，", ",", "。")
_RELATIVE = (
    ("最近30天", "DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY)", "CURRENT_DATE()", "stat_date >= {lower} AND stat_date <= {upper}"),
    ("近30天", "DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY)", "CURRENT_DATE()", "stat_date >= {lower} AND stat_date <= {upper}"),
    ("最近7天", "DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)", "CURRENT_DATE()", "stat_date >= {lower} AND stat_date <= {upper}"),
    ("近7天", "DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)", "CURRENT_DATE()", "stat_date >= {lower} AND stat_date <= {upper}"),
    ("前天", "DATE_SUB(CURRENT_DATE(), INTERVAL 2 DAY)", "DATE_SUB(CURRENT_DATE(), INTERVAL 1 DAY)", "stat_date >= {lower} AND stat_date < {upper}"),
    ("昨天", "DATE_SUB(CURRENT_DATE(), INTERVAL 1 DAY)", "CURRENT_DATE()", "stat_date >= {lower} AND stat_date < {upper}"),
    ("昨日", "DATE_SUB(CURRENT_DATE(), INTERVAL 1 DAY)", "CURRENT_DATE()", "stat_date >= {lower} AND stat_date < {upper}"),
    ("今天", "CURRENT_DATE()", "DATE_ADD(CURRENT_DATE(), INTERVAL 1 DAY)", "stat_date >= {lower} AND stat_date < {upper}"),
    ("今日", "CURRENT_DATE()", "DATE_ADD(CURRENT_DATE(), INTERVAL 1 DAY)", "stat_date >= {lower} AND stat_date < {upper}"),
    ("本月", "DATE_FORMAT(CURRENT_DATE(), '%Y-%m-01')", "DATE_ADD(DATE_FORMAT(CURRENT_DATE(), '%Y-%m-01'), INTERVAL 1 MONTH)", "stat_date >= {lower} AND stat_date < {upper}"),
)
_DAILY_PHRASES = ("按日", "按天", "每天", "各日")


def _expression_ok(expression: str) -> bool:
    text = " ".join((expression or "").split())
    agg = r"(SUM|AVG|COUNT|MIN|MAX)\([A-Za-z_][A-Za-z0-9_]*\)"
    return re.fullmatch(agg, text) is not None or re.fullmatch(agg + r" / NULLIF\(" + agg + r", 0\)", text) is not None


@dataclass
class Dimension:
    name: str
    column: str
    label: str
    aliases: list
    group_phrases: list
    values: dict


@dataclass
class Metric:
    name: str
    label: str
    aliases: list
    description: str
    expression: str
    result_name: str
    filters: list
    dimensions: list
    table: str
    time_column: str
    grain: str


@dataclass
class Catalog:
    table: str
    time_column: str
    grain: str
    dimensions: dict
    metrics: list
    source: str = ""
    _vectors: dict = field(default_factory=dict)

    def embedding_text(self, metric: Metric) -> str:
        alias_text = " ".join(metric.aliases)
        return f"{metric.label} {metric.name} {alias_text} {metric.description}"


def resolve_metrics_path() -> Optional[str]:
    """METRICS_FILE 优先。否则用 gitignore 的 config/metrics.yaml。都没有则不用指标层。"""
    explicit = os.environ.get("METRICS_FILE", "").strip()
    if explicit:
        return explicit
    default = os.path.join("config", "metrics.yaml")
    if os.path.isfile(default):
        return default
    return None


def load_catalog(path: str) -> Catalog:
    errors = validate_metrics_file(path)
    if errors:
        raise ValueError("；".join(errors))
    with open(path, "r", encoding="utf-8") as handle:
        document = yaml.safe_load(handle) or {}
    return _catalog_from(document, path)


def validate_metrics_file(path: str) -> list:
    if not path:
        return []
    if not os.path.isfile(path):
        return ["指标定义文件不存在"]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
    except yaml.YAMLError:
        return ["指标定义文件不是合法 YAML"]
    return validate_document(document if isinstance(document, dict) else {})


def validate_document(document: dict) -> list:
    errors = []
    table = str(document.get("table") or "")
    time_column = str(document.get("time_column") or "")
    grain = str(document.get("grain") or "")
    if not _IDENT.match(table):
        errors.append("table 必须是标识符")
    if not _IDENT.match(time_column):
        errors.append("time_column 必须是标识符")
    if grain not in {"day", "week", "month"}:
        errors.append("grain 只能是 day、week 或 month")
    dimensions = document.get("dimensions") or {}
    if not isinstance(dimensions, dict) or not dimensions:
        errors.append("dimensions 不能为空")
    else:
        for name, spec in dimensions.items():
            errors.extend(_validate_dimension(name, spec))
    metrics = document.get("metrics") or []
    if not isinstance(metrics, list) or not metrics:
        errors.append("metrics 不能为空")
    else:
        seen = set()
        for spec in metrics:
            errors.extend(_validate_metric(spec, dimensions, seen))
    return errors


def metrics_errors() -> list:
    path = resolve_metrics_path()
    if path is None:
        return []
    return validate_metrics_file(path)


def require_valid_metrics() -> None:
    errors = metrics_errors()
    if errors:
        raise SystemExit("指标定义无法加载:\n" + "\n".join(f"- {item}" for item in errors))


def match_question(question: str, catalog: Catalog, embed: Optional[Callable[[str], list]] = None, threshold: float = None) -> list:
    """别名优先。没有别名命中时，用向量相似度和阈值找指标。"""
    text = question or ""
    alias_hits = []
    for metric in catalog.metrics:
        longest = _longest_alias(text, metric)
        if longest:
            alias_hits.append((len(longest), metric, "alias"))
    if alias_hits:
        alias_hits.sort(key=lambda item: item[0], reverse=True)
        best = alias_hits[0][0]
        return [_public_match(metric, "alias", 1.0) for length, metric, _ in alias_hits if length == best]

    if threshold is None:
        raw = os.environ.get("METRIC_MATCH_THRESHOLD", "0.82").strip()
        try:
            threshold = float(raw)
        except ValueError:
            threshold = 0.82
    embed = embed or _default_embed
    query_vector = embed(text)
    scored = []
    for metric in catalog.metrics:
        vector = catalog._vectors.get(metric.name)
        if vector is None:
            vector = embed(catalog.embedding_text(metric))
            catalog._vectors[metric.name] = vector
        score = _cosine(query_vector, vector)
        if score >= threshold:
            scored.append((score, metric))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [_public_match(metric, "embedding", score) for score, metric in scored[:3]]


def compile_simple(question: str, catalog: Catalog) -> Optional[dict]:
    """只编译指标、一个时间范围、已知维度过滤和分组都说清楚的问题。"""
    matches = match_question(question, catalog, embed=lambda text: [0.0])
    alias_matches = [item for item in matches if item["via"] == "alias"]
    if len(alias_matches) != 1:
        return None
    metric = _metric_by_name(catalog, alias_matches[0]["name"])
    if metric is None:
        return None
    remaining = question or ""
    time_sql, remaining = _consume_time(remaining, catalog.time_column)
    if not time_sql:
        return None
    group_column, remaining = _consume_group(remaining, catalog, metric)
    filters, remaining = _consume_filters(remaining, catalog, metric)
    remaining = _strip_dimension_words(remaining, catalog)
    remaining = _strip_aliases(remaining, metric)
    remaining = _strip_fillers(remaining)
    if remaining.strip():
        return None
    sql = _render_sql(metric, time_sql, filters, group_column)
    return {
        "intent": "metric",
        "sql": sql,
        "table": metric.table,
        "metrics": [metric.name],
        "time_range": "metric",
        "needs_comparison": False,
        "from_metric": True,
        "matched_metrics": [_public_match(metric, "alias", 1.0)],
    }


def metric_prompt_block(question: str, catalog: Catalog) -> str:
    matches = match_question(question, catalog)
    if not matches:
        return ""
    lines = ["## 指标约束（必须遵守，不要改口径）"]
    for item in matches:
        metric = _metric_by_name(catalog, item["name"])
        if metric is None:
            continue
        dims = ", ".join(metric.dimensions) or "无"
        filters = "；".join(f"{one['column']} = '{one['value']}'" for one in metric.filters) or "无"
        lines.append(
            f"- 指标 {metric.label}（{metric.name}）：表 {metric.table}，"
            f"表达式 {metric.expression}，结果列 {metric.result_name}，"
            f"时间列 {metric.time_column}（{metric.grain}），"
            f"固定过滤 {filters}，可用维度 {dims}。"
        )
    lines.append("只能使用上面的表、表达式和维度。不能换成别的算法或别的表。")
    return "\n".join(lines)


def format_metric_banner(matched) -> str:
    rows = list(matched or [])
    if not rows:
        return ""
    text = "、".join(f"{item.get('label')}（{item.get('name')}）" for item in rows)
    return f"使用指标: {text}\n"


def get_catalog() -> Optional[Catalog]:
    path = resolve_metrics_path()
    if not path or not os.path.isfile(path):
        return None
    return load_catalog(path)


def _catalog_from(document: dict, path: str) -> Catalog:
    dimensions = {}
    for name, spec in (document.get("dimensions") or {}).items():
        values = {}
        for canonical, aliases in (spec.get("values") or {}).items():
            values[str(canonical)] = [str(item) for item in aliases]
        dimensions[str(name)] = Dimension(
            name=str(name),
            column=str(spec["column"]),
            label=str(spec.get("label") or name),
            aliases=[str(item) for item in spec.get("aliases") or []],
            group_phrases=[str(item) for item in spec.get("group_phrases") or []],
            values=values,
        )
    table = str(document["table"])
    time_column = str(document["time_column"])
    grain = str(document["grain"])
    metrics = []
    for spec in document["metrics"]:
        metrics.append(Metric(
            name=str(spec["name"]),
            label=str(spec.get("label") or spec["name"]),
            aliases=[str(item) for item in spec.get("aliases") or []],
            description=str(spec.get("description") or ""),
            expression=" ".join(str(spec["expression"]).split()),
            result_name=str(spec.get("result_name") or spec["name"]),
            filters=[{"column": str(item["column"]), "value": str(item["value"])} for item in spec.get("filters") or []],
            dimensions=[str(item) for item in spec.get("dimensions") or []],
            table=table,
            time_column=time_column,
            grain=grain,
        ))
    return Catalog(table, time_column, grain, dimensions, metrics, source=path)


def _validate_dimension(name, spec) -> list:
    errors = []
    if not isinstance(spec, dict):
        return [f"维度 {name} 格式不对"]
    if not _IDENT.match(str(name)) or not _IDENT.match(str(spec.get("column") or "")):
        errors.append(f"维度 {name} 的名字或列名不合法")
    values = spec.get("values") or {}
    if not isinstance(values, dict) or not values:
        errors.append(f"维度 {name} 缺少取值")
    return errors


def _validate_metric(spec, dimensions, seen) -> list:
    if not isinstance(spec, dict):
        return ["存在格式不对的指标"]
    name = str(spec.get("name") or "")
    errors = []
    if not _IDENT.match(name):
        errors.append("指标 name 不合法")
    elif name in seen:
        errors.append(f"指标 {name} 重复")
    else:
        seen.add(name)
    if not spec.get("aliases"):
        errors.append(f"指标 {name} 缺少 aliases")
    expression = " ".join(str(spec.get("expression") or "").split())
    if not _expression_ok(expression):
        errors.append(f"指标 {name} 的 expression 只允许聚合，或聚合除以 NULLIF(聚合, 0)")
    result_name = str(spec.get("result_name") or name)
    if not _IDENT.match(result_name):
        errors.append(f"指标 {name} 的 result_name 不合法")
    for item in spec.get("filters") or []:
        column = str((item or {}).get("column") or "")
        if not _IDENT.match(column):
            errors.append(f"指标 {name} 的过滤列不合法")
        if not str((item or {}).get("value") or ""):
            errors.append(f"指标 {name} 的过滤值不能为空")
    for dim in spec.get("dimensions") or []:
        if dim not in dimensions:
            errors.append(f"指标 {name} 引用了不存在的维度 {dim}")
    return errors


def _public_match(metric: Metric, via: str, score: float) -> dict:
    return {
        "name": metric.name,
        "label": metric.label,
        "via": via,
        "score": round(float(score), 4),
        "table": metric.table,
        "expression": metric.expression,
    }


def _metric_by_name(catalog: Catalog, name: str) -> Optional[Metric]:
    for metric in catalog.metrics:
        if metric.name == name:
            return metric
    return None


def _longest_alias(text: str, metric: Metric) -> str:
    found = ""
    for alias in [metric.label, metric.name, *metric.aliases]:
        if alias and alias in text and len(alias) > len(found):
            found = alias
    return found


def _consume_time(text: str, column: str):
    match = _RANGE.search(text)
    if match:
        start, end = match.group(1), match.group(2)
        clause = f"{column} >= '{start}' AND {column} <= '{end}'"
        return clause, text[:match.start()] + text[match.end():]
    match = _MONTH.search(text)
    if match:
        year = int(match.group(1))
        month = int(match.group(2))
        if not 1 <= month <= 12:
            return None, text
        start = f"{year:04d}-{month:02d}-01"
        if month == 12:
            end = f"{year + 1:04d}-01-01"
        else:
            end = f"{year:04d}-{month + 1:02d}-01"
        clause = f"{column} >= '{start}' AND {column} < '{end}'"
        return clause, text[:match.start()] + text[match.end():]
    for phrase, lower, upper, template in _RELATIVE:
        if phrase in text:
            clause = template.format(lower=lower, upper=upper).replace("stat_date", column)
            return clause, text.replace(phrase, " ", 1)
    match = _SINGLE.search(text)
    if match and _DATE.match(match.group(1)):
        day = match.group(1)
        clause = f"{column} = '{day}'"
        return clause, text[:match.start()] + text[match.end():]
    return None, text


def _consume_group(text: str, catalog: Catalog, metric: Metric):
    for phrase in _DAILY_PHRASES:
        if phrase in text:
            return catalog.time_column, text.replace(phrase, " ", 1)
    for name in metric.dimensions:
        dimension = catalog.dimensions.get(name)
        if dimension is None:
            continue
        for phrase in dimension.group_phrases:
            if phrase in text:
                return dimension.column, text.replace(phrase, " ", 1)
    return None, text


def _consume_filters(text: str, catalog: Catalog, metric: Metric):
    filters = list(metric.filters)
    used_columns = {item["column"] for item in filters}
    protected = [metric.label, metric.name, *metric.aliases]
    for name in metric.dimensions:
        dimension = catalog.dimensions.get(name)
        if dimension is None or dimension.column in used_columns:
            continue
        found = None
        found_alias = ""
        for canonical, aliases in dimension.values.items():
            for alias in sorted(aliases, key=len, reverse=True):
                if not alias or alias not in text or len(alias) <= len(found_alias):
                    continue
                if any(alias != whole and alias in whole and whole in text for whole in protected):
                    continue
                found = canonical
                found_alias = alias
        if found is not None:
            filters.append({"column": dimension.column, "value": found})
            text = text.replace(found_alias, " ", 1)
            used_columns.add(dimension.column)
    return filters, text


def _strip_dimension_words(text: str, catalog: Catalog) -> str:
    words = []
    for dimension in catalog.dimensions.values():
        words.extend([dimension.label, *dimension.aliases, *dimension.group_phrases])
    for word in sorted(set(words), key=len, reverse=True):
        if word:
            text = text.replace(word, " ")
    return text


def _strip_aliases(text: str, metric: Metric) -> str:
    for alias in sorted([metric.label, metric.name, *metric.aliases], key=len, reverse=True):
        if alias:
            text = text.replace(alias, " ")
    return text


def _strip_fillers(text: str) -> str:
    for filler in sorted(_FILLERS, key=len, reverse=True):
        text = text.replace(filler, " ")
    return text


def _render_sql(metric: Metric, time_sql: str, filters: list, group_column: Optional[str]) -> str:
    conditions = [time_sql]
    for item in filters:
        conditions.append(f"{item['column']} = '{_literal(item['value'])}'")
    where = " AND ".join(conditions)
    if group_column:
        return (
            f"SELECT {group_column}, {metric.expression} AS {metric.result_name} "
            f"FROM {metric.table} WHERE {where} GROUP BY {group_column}"
        )
    return (
        f"SELECT {metric.expression} AS {metric.result_name} "
        f"FROM {metric.table} WHERE {where}"
    )


def _literal(value: str) -> str:
    return str(value).replace("'", "''")


def _default_embed(text: str) -> list:
    from learning.embeddings import embed_text

    return embed_text(text)


def _cosine(left: list, right: list) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot / (left_norm * right_norm)
