"""只执行标准 SQL，确认演示库能跑。不调用模型。"""

from __future__ import annotations

import os

from eval.cases import load_cases


def run_gold(cases: list, execute) -> dict:
    failures = []
    for case in cases:
        try:
            result = execute(case["gold_sql"])
        except Exception as exc:
            failures.append({"id": case.get("id"), "error": str(exc)})
            continue
        if not result or not result.get("success", True):
            failures.append({
                "id": case.get("id"),
                "error": (result or {}).get("error") or "执行失败",
            })
    return {
        "total": len(cases),
        "passed": len(cases) - len(failures),
        "failures": failures,
    }


def mysql_execute(sql: str) -> dict:
    import pymysql

    connection = pymysql.connect(
        host=os.environ.get("DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("DB_PORT", "3306")),
        user=os.environ.get("DB_USER", ""),
        password=os.environ.get("DB_PASSWORD", ""),
        database=os.environ.get("DB_NAME", ""),
        charset="utf8mb4",
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql)
            rows = cursor.fetchall()
            cols = [item[0] for item in cursor.description] if cursor.description else []
        return {"success": True, "cols": cols, "rows": [list(row) for row in rows], "row_count": len(rows)}
    finally:
        connection.close()


def main(path: str = None) -> int:
    from eval.cases import resolve_cases_path

    cases = load_cases(path or resolve_cases_path())
    if os.environ.get("DEMO_MODE") != "1" or os.environ.get("DB_NAME") != "skadi_demo":
        raise SystemExit("拒绝执行：gold SQL 只能打到 DEMO_MODE=1 且 DB_NAME=skadi_demo。")
    report = run_gold(cases, mysql_execute)
    print(f"gold {report['passed']}/{report['total']}")
    for failure in report["failures"]:
        print(f"FAIL {failure['id']}: {failure['error']}")
    return 0 if not report["failures"] else 1
