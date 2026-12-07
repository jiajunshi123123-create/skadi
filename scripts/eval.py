#!/usr/bin/env python3
"""运行 NL-to-SQL 评测。默认不进 CI。

  python scripts/eval.py              # 生成 SQL 并和 gold 的执行结果比较
  python scripts/eval.py --gold-only  # 只确认 gold SQL 能在演示库执行
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> None:
    parser = argparse.ArgumentParser(description="评测自然语言到 SQL")
    parser.add_argument("--cases", default="", help="用例文件。默认 EVAL_CASES_FILE，否则 eval/cases.yaml，再否则演示用例")
    parser.add_argument("--output", default="", help="报告目录，默认 output/eval")
    parser.add_argument("--gold-only", action="store_true", help="不调用模型，只执行 gold SQL")
    args = parser.parse_args()
    if args.gold_only:
        from eval.gold import main as gold_main

        raise SystemExit(gold_main(args.cases or None))
    from eval.runner import run_cli

    run_cli(args.cases or None, args.output or None)


if __name__ == "__main__":
    main()
