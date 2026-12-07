"""指标层、结果比较和演示用例。不调用模型，也不要求数据库。"""

import os
import tempfile
import textwrap
import unittest

os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test-not-real")
os.environ.setdefault("EMBEDDING_BACKEND", "hash")

from agents.sql_guard import prepare_sql
from eval.cases import load_cases, validate_cases_file
from eval.compare import normalize_sql, results_match, sql_exact_match
from eval.runner import evaluate
from metrics.catalog import (
    compile_simple,
    format_metric_banner,
    load_catalog,
    match_question,
    validate_document,
)
from permission_manager import PermissionDenied


def _catalog():
    return load_catalog(os.path.join("config", "metrics.demo.yaml"))


class CompareTests(unittest.TestCase):
    def test_ignores_row_order_and_aligns_columns_by_name(self):
        gold = {"cols": ["channel", "dau"], "rows": [["App", 10], ["网页", 4]]}
        predicted = {"cols": ["dau", "channel"], "rows": [[4, "网页"], [10.0000001, "App"]]}
        self.assertTrue(results_match(gold, predicted, order_sensitive=False))
        self.assertFalse(results_match(gold, predicted, order_sensitive=True))

    def test_numeric_tolerance_and_nulls(self):
        gold = {"cols": ["gmv"], "rows": [[100.0], [None]]}
        predicted = {"cols": ["gmv"], "rows": [[None], [100.00000001]]}
        self.assertTrue(results_match(gold, predicted))
        far = {"cols": ["gmv"], "rows": [[None], [120]]}
        self.assertFalse(results_match(gold, far))

    def test_sql_exact_match_ignores_case_and_space_outside_literals(self):
        left = "SELECT SUM(dau) AS dau FROM demo_daily_metrics WHERE channel = 'App'"
        right = "select  sum(dau)  as dau from demo_daily_metrics where channel = 'App';"
        self.assertTrue(sql_exact_match(left, right))
        self.assertNotEqual(normalize_sql("SELECT 'AbC'"), normalize_sql("SELECT 'abc'"))


class MetricTests(unittest.TestCase):
    def setUp(self):
        self.catalog = _catalog()

    def test_demo_file_loads(self):
        names = {metric.name for metric in self.catalog.metrics}
        self.assertIn("dau", names)
        self.assertIn("aov", names)
        self.assertEqual(self.catalog.table, "demo_daily_metrics")

    def test_invalid_expression_is_rejected(self):
        document = {
            "table": "demo_daily_metrics",
            "time_column": "stat_date",
            "grain": "day",
            "dimensions": {"channel": {"column": "channel", "values": {"App": ["App"]}}},
            "metrics": [{
                "name": "bad",
                "aliases": ["坏指标"],
                "expression": "dau * 2",
                "dimensions": ["channel"],
            }],
        }
        errors = validate_document(document)
        self.assertTrue(any("expression" in item for item in errors))

    def test_alias_compiles_and_embedding_can_match(self):
        compiled = compile_simple("2026-11-25的日活是多少", self.catalog)
        self.assertIn("SUM(dau)", compiled["sql"])
        self.assertEqual(compiled["matched_metrics"][0]["name"], "dau")
        self.assertIn("日活", format_metric_banner(compiled["matched_metrics"]))

        def embed(text):
            if "人数" in text or "日活跃用户" in text:
                return [1.0, 0.0]
            return [0.0, 1.0]

        matched = match_question("活跃人数怎么样", self.catalog, embed=embed, threshold=0.8)
        self.assertEqual(matched[0]["name"], "dau")
        self.assertEqual(matched[0]["via"], "embedding")

    def test_compiler_refuses_unstructured_questions(self):
        self.assertIsNone(compile_simple("2026-09-15 那天是不是特别忙", self.catalog))

    def test_compiled_sql_still_goes_through_role_checks(self):
        sql = compile_simple("2026-11-25的日活是多少", self.catalog)["sql"]
        allowed = {
            "role_id": "demo_analyst",
            "role_name": "演示分析",
            "allowed_tables": ["demo_daily_metrics"],
            "mandatory_filters": {},
            "allow_user_detail": False,
        }
        self.assertIn("demo_daily_metrics", prepare_sql(sql, allowed).lower())
        denied = dict(allowed, role_id="sales", role_name="销售", allowed_tables=["other_table"])
        with self.assertRaises(PermissionDenied):
            prepare_sql(sql, denied)

    def test_every_structured_demo_case_matches_its_gold_sql(self):
        cases = load_cases(os.path.join("eval", "cases.demo.yaml"))
        self.assertGreaterEqual(len(cases), 50)
        self.assertLessEqual(len(cases), 100)
        for case in cases:
            compiled = compile_simple(case["question"], self.catalog)
            if case.get("needs_llm"):
                self.assertIsNone(compiled, case["id"])
                continue
            self.assertIsNotNone(compiled, case["id"])
            self.assertTrue(sql_exact_match(case["gold_sql"], compiled["sql"]), case["id"])


class EvalHarnessTests(unittest.TestCase):
    def test_case_file_rejects_duplicates_and_writes(self):
        raw = textwrap.dedent("""
        cases:
          - id: one
            question: 问题
            gold_sql: SELECT 1
          - id: one
            question: 另一个
            gold_sql: DELETE FROM demo_daily_metrics
        """)
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cases.yaml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(raw)
            errors = validate_cases_file(path)
        self.assertTrue(any("重复" in item for item in errors))
        self.assertTrue(any("只读" in item for item in errors))

    def test_runner_counts_execution_matches_without_a_model(self):
        cases = [{
            "id": "one",
            "question": "2026-11-25的日活是多少",
            "gold_sql": "SELECT 1 AS dau",
            "tags": {"metric": "dau"},
            "order_sensitive": False,
        }]

        def generate(question, role):
            return {"sql": "SELECT 1 AS dau", "error": ""}

        def execute(sql):
            return {"success": True, "cols": ["dau"], "rows": [[1]]}

        summary = evaluate(cases, generate, execute)
        self.assertEqual(summary["execution_accuracy"], 1.0)
        self.assertEqual(summary["failures"], [])

    def test_private_case_and_metric_paths_are_gitignored(self):
        with open(".gitignore", encoding="utf-8") as handle:
            ignored = handle.read()
        self.assertIn("config/metrics.yaml", ignored)
        self.assertIn("eval/cases.yaml", ignored)


class StartupMetricTests(unittest.TestCase):
    def test_missing_private_file_is_not_required(self):
        from config.startup_check import validate_entrypoint

        saved = os.environ.get("METRICS_FILE")
        os.environ.pop("METRICS_FILE", None)
        try:
            self.assertEqual(__import__("metrics.catalog", fromlist=["metrics_errors"]).metrics_errors(), [])
        finally:
            if saved is None:
                os.environ.pop("METRICS_FILE", None)
            else:
                os.environ["METRICS_FILE"] = saved
            validate_entrypoint  # 导入本身不应因为没有 metrics.yaml 失败

    def test_broken_metrics_file_fails_validation(self):
        from config.startup_check import StartupConfigError, validate_entrypoint
        from tests.test_health_and_config import _VALID

        saved_env = {name: os.environ.get(name) for name in list(_VALID) + ["METRICS_FILE"]}
        for name, value in _VALID.items():
            os.environ[name] = value
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "metrics.yaml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("table: []\n")
            os.environ["METRICS_FILE"] = path
            try:
                with self.assertRaises(StartupConfigError):
                    validate_entrypoint("web")
            finally:
                for name, value in saved_env.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value
