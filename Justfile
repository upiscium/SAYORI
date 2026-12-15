# 各コンポーネントの試験と検査をまとめて走らせる。

default: check

check: api-lint api-test

api-lint:
    cd components/inbox-api && uv run ruff check . && uv run ruff format --check .

api-test:
    cd components/inbox-api && uv run pytest -q

api-dev:
    cd components/inbox-api && uv run uvicorn sayori_inbox.app:create_app --factory --reload --port 8400
