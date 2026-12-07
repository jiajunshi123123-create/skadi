"""对每条用例走真正的 SQL 生成，再用执行结果打分。"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone

from eval.cases import load_cases, resolve_cases_path
from eval.compare import results_match, sql_exact_match
from eval.gold import mysql_execute

DEMO_ROLE = {
    "role_id": "demo_analyst",
    "role_name": "演示分析",
    "allowed_tables": ["demo_daily_metrics"],
    "mandatory_filters": {},
    "max_query_days": 400,
    "allow_user_detail": False,
    "staff_id": "demo-user",
    "staff_name": "演示用户",
}


async def generate_sql(question: str, role: dict = None) -> dict:
    """和线上一样先过指标层，再交给 PlanAgent。返回的 SQL 再过 enforce_sql。"""
    from agents.plan_agent import PlanAgent
    from agents.sql_guard import prepare_sql

    role = role or DEMO_ROLE
    planner = PlanAgent()
    plan = await planner.plan(question, user_role=role)
    sql = (plan or {}).get("sql") or ""
    if not sql:
        return {"plan": plan, "sql": "", "error": (plan or {}).get("error") or "没有生成 SQL"}
    try:
        enforced = prepare_sql(sql, role)
    except Exception as exc:
        return {"plan": plan, "sql": sql, "error": str(exc)}
    return {"plan": plan, "sql": enforced, "error": ""}


def evaluate(cases: list, generate, execute, role: dict = None) -> dict:
    role = role or DEMO_ROLE
    rows = []
    for case in cases:
        predicted = generate(case["question"], role)
        record = _score_case(case, predicted, execute)
        rows.append(record)
    return _summarize(rows)


def _score_case(case: dict, predicted: dict, execute) -> dict:
    order_sensitive = bool(case.get("order_sensitive"))
    gold_sql = case["gold_sql"]
    predicted_sql = (predicted or {}).get("sql") or ""
    record = {
        "id": case.get("id"),
        "question": case.get("question"),
        "tags": case.get("tags") or {},
        "gold_sql": gold_sql,
        "predicted_sql": predicted_sql,
        "exact_match": sql_exact_match(gold_sql, predicted_sql) if predicted_sql else False,
        "execution_match": False,
        "error": (predicted or {}).get("error") or "",
    }
    if not predicted_sql:
        return record
    try:
        gold_result = execute(gold_sql)
        predicted_result = execute(predicted_sql)
    except Exception as exc:
        record["error"] = str(exc)
        return record
    if not gold_result.get("success", True) or not predicted_result.get("success", True):
        record["error"] = predicted_result.get("error") or gold_result.get("error") or "执行失败"
        return record
    record["execution_match"] = results_match(
        gold_result,
        predicted_result,
        order_sensitive=order_sensitive,
    )
    return record


def _summarize(rows: list) -> dict:
    total = len(rows)
    execution_hits = sum(1 for row in rows if row["execution_match"])
    exact_hits = sum(1 for row in rows if row["exact_match"])
    by_tag = {}
    for row in rows:
        for key, value in (row.get("tags") or {}).items():
            tag = f"{key}:{value}"
            bucket = by_tag.setdefault(tag, {"n": 0, "execution_hits": 0, "exact_hits": 0})
            bucket["n"] += 1
            bucket["execution_hits"] += 1 if row["execution_match"] else 0
            bucket["exact_hits"] += 1 if row["exact_match"] else 0
    for bucket in by_tag.values():
        bucket["execution_accuracy"] = _rate(bucket["execution_hits"], bucket["n"])
        bucket["exact_match_accuracy"] = _rate(bucket["exact_hits"], bucket["n"])
    failures = [row for row in rows if not row["execution_match"]]
    return {
        "total": total,
        "execution_accuracy": _rate(execution_hits, total),
        "exact_match_accuracy": _rate(exact_hits, total),
        "execution_hits": execution_hits,
        "exact_hits": exact_hits,
        "by_tag": by_tag,
        "failures": failures,
        "cases": rows,
    }


def _rate(hits: int, total: int) -> float:
    if not total:
        return 0.0
    return round(hits / total, 4)


def write_reports(summary: dict, directory: str) -> tuple:
    os.makedirs(directory, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = os.path.join(directory, f"eval-{stamp}.json")
    md_path = os.path.join(directory, f"eval-{stamp}.md")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2, default=str)
    with open(md_path, "w", encoding="utf-8") as handle:
        handle.write(_markdown(summary))
    latest_json = os.path.join(directory, "latest.json")
    latest_md = os.path.join(directory, "latest.md")
    with open(latest_json, "w", encoding="utf-8") as handle:
        json.dump(summary, handle, ensure_ascii=False, indent=2, default=str)
    with open(latest_md, "w", encoding="utf-8") as handle:
        handle.write(_markdown(summary))
    return json_path, md_path


def _markdown(summary: dict) -> str:
    lines = [
        "# NL-to-SQL 评测",
        "",
        f"- 用例数: {summary['total']}",
        f"- 执行结果准确率: {summary['execution_accuracy']}",
        f"- SQL 精确匹配率: {summary['exact_match_accuracy']}",
        "",
        "## 按标签",
        "",
        "| 标签 | 数量 | 执行准确率 | 精确匹配 |",
        "| --- | --- | --- | --- |",
    ]
    for tag, bucket in sorted(summary.get("by_tag") or {}.items()):
        lines.append(
            f"| {tag} | {bucket['n']} | {bucket['execution_accuracy']} | {bucket['exact_match_accuracy']} |"
        )
    lines.extend(["", "## 失败", ""])
    failures = summary.get("failures") or []
    if not failures:
        lines.append("没有失败。")
    for row in failures:
        lines.append(f"### {row['id']}")
        lines.append("")
        lines.append(f"问题: {row['question']}")
        lines.append("")
        lines.append("```sql")
        lines.append(row.get("gold_sql") or "")
        lines.append("```")
        lines.append("")
        lines.append("```sql")
        lines.append(row.get("predicted_sql") or "")
        lines.append("```")
        if row.get("error"):
            lines.append("")
            lines.append(f"错误: {row['error']}")
        lines.append("")
    return "\n".join(lines)


def run_cli(cases_path: str = None, output_dir: str = None) -> dict:
    if os.environ.get("DEMO_MODE") != "1" or os.environ.get("DB_NAME") != "skadi_demo":
        raise SystemExit("拒绝执行：评测只能打到 DEMO_MODE=1 且 DB_NAME=skadi_demo。")
    path = cases_path or resolve_cases_path()
    cases = load_cases(path)
    os.environ.setdefault("METRICS_FILE", os.path.join("config", "metrics.demo.yaml"))

    def generate(question, role):
        return asyncio.run(generate_sql(question, role))

    summary = evaluate(cases, generate, mysql_execute)
    summary["cases_file"] = path
    summary["metrics_file"] = os.environ.get("METRICS_FILE", "")
    directory = output_dir or os.environ.get("EVAL_REPORT_DIR", os.path.join("output", "eval"))
    json_path, md_path = write_reports(summary, directory)
    summary["report_json"] = json_path
    summary["report_markdown"] = md_path
    print(
        f"execution {summary['execution_hits']}/{summary['total']} "
        f"({summary['execution_accuracy']}), exact {summary['exact_hits']}/{summary['total']}"
    )
    print(md_path)
    return summary
