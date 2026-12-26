# 各コンポーネントの試験と検査をまとめて走らせる。

default: check

check: api-lint api-test runner-check report-check worker-check web-lint web-build

api-lint:
    cd components/inbox-api && uv run ruff check . && uv run ruff format --check .

api-test:
    cd components/inbox-api && uv run pytest -q

api-dev:
    cd components/inbox-api && uv run uvicorn sayori_inbox.app:create_app --factory --reload --port 8400

web-install:
    cd components/inbox-web && npm ci

web-lint: web-install
    cd components/inbox-web && npm run lint

web-build: web-install
    cd components/inbox-web && npm run build

web-dev: web-install
    cd components/inbox-web && INBOX_API_URL=http://127.0.0.1:8400 npm run dev

# 通し試験：本物の inbox-api と、開発用に起動した画面を使う（PC とスマホの画面幅）。
web-e2e: web-install
    cd components/inbox-web && npx playwright test

# runner（標準ライブラリだけ）：検査と試験。
runner-check:
    cd components/runner && ruff check . && ruff format --check . && python3 -m unittest discover -s tests -t .

# 返事待ちのセッションの報告（標準ライブラリだけ）：検査と試験。
report-check:
    cd components/report && ruff check . && ruff format --check . && python3 -m unittest discover -s tests -t .

# 作業役：検査と試験（Claude は起動しない）。
worker-check:
    cd components/worker && uv run ruff check . && uv run ruff format --check . && uv run pytest -q
