.PHONY: demo eval eval-gold

# 只启动演示栈。不会读取仓库根目录的 .env，也不会拉起生产 compose。
demo:
	test -f config/demo.env || cp config/demo.env.example config/demo.env
	docker compose -f docker-compose.demo.yml up --build

# 对演示库跑 NL-to-SQL 评测。需要演示库已经起来，并且环境里有可用的模型密钥。
# 真实用例放到 gitignore 的 eval/cases.yaml，或设置 EVAL_CASES_FILE。
eval:
	DEMO_MODE=1 DB_NAME=$${DB_NAME:-skadi_demo} \
	METRICS_FILE=$${METRICS_FILE:-config/metrics.demo.yaml} \
	python scripts/eval.py

# 不调用模型，只确认 gold SQL 能在演示库执行。
eval-gold:
	DEMO_MODE=1 DB_NAME=$${DB_NAME:-skadi_demo} \
	python scripts/eval.py --gold-only
