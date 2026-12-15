# 各コンポーネントの試験と検査をまとめて走らせる。

default: check

check: api-lint api-test web-lint web-build

api-lint:
    cd components/inbox-api && uv run ruff check . && uv run ruff format --check .

api-test:
    cd components/inbox-api && uv run pytest -q

api-dev:
    cd components/inbox-api && uv run uvicorn sayori_inbox.app:create_app --factory --reload --port 8400

web-install:
    cd components/inbox-web && npm ci

web-lint: web-install
    cd components/inbox-web && npm run lint && npx tsc --noEmit

web-build: web-install
    cd components/inbox-web && npm run build

web-dev: web-install
    cd components/inbox-web && INBOX_API_URL=http://127.0.0.1:8400 npm run dev
