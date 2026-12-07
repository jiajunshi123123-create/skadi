"""读取评测用例。仓库里只提交演示用例，真实用例走 EVAL_CASES_FILE。"""

from __future__ import annotations

import os
from typing import Optional

import yaml

REQUIRED = ("id", "question", "gold_sql")


def resolve_cases_path() -> str:
    explicit = os.environ.get("EVAL_CASES_FILE", "").strip()
    if explicit:
        return explicit
    private = os.path.join("eval", "cases.yaml")
    if os.path.isfile(private):
        return private
    return os.path.join("eval", "cases.demo.yaml")


def load_cases(path: str) -> list:
    errors = validate_cases_file(path)
    if errors:
        raise ValueError("；".join(errors))
    with open(path, "r", encoding="utf-8") as handle:
        document = yaml.safe_load(handle) or {}
    return list(document.get("cases") or [])


def validate_cases_file(path: str) -> list:
    if not path or not os.path.isfile(path):
        return ["评测用例文件不存在"]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
    except yaml.YAMLError:
        return ["评测用例文件不是合法 YAML"]
    if not isinstance(document, dict):
        return ["评测用例文件的顶层必须是映射"]
    cases = document.get("cases")
    if not isinstance(cases, list) or not cases:
        return ["cases 不能为空"]
    errors = []
    seen = set()
    for index, case in enumerate(cases, start=1):
        if not isinstance(case, dict):
            errors.append(f"第 {index} 条不是映射")
            continue
        for key in REQUIRED:
            if not str(case.get(key) or "").strip():
                errors.append(f"第 {index} 条缺少 {key}")
        case_id = str(case.get("id") or "")
        if case_id in seen:
            errors.append(f"用例 id 重复: {case_id}")
        seen.add(case_id)
        sql = str(case.get("gold_sql") or "").strip()
        if sql and not _readonly(sql):
            errors.append(f"{case_id} 的 gold_sql 不是单条只读查询")
        tags = case.get("tags") or {}
        if tags and not isinstance(tags, dict):
            errors.append(f"{case_id} 的 tags 必须是映射")
    if not 50 <= len(cases) <= 100 and path.endswith("cases.demo.yaml"):
        errors.append(f"演示用例应有 50 到 100 条，当前 {len(cases)} 条")
    return errors


def _readonly(sql: str) -> bool:
    stripped = sql.strip().rstrip(";").strip()
    if ";" in stripped:
        return False
    head = stripped.lstrip("(").lower()
    if not (head.startswith("select") or head.startswith("with")):
        return False
    banned = ("insert ", "update ", "delete ", "drop ", "alter ", "create ", "truncate ")
    lowered = f" {stripped.lower()} "
    return not any(token in lowered for token in banned)
