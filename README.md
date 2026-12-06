# Claims CRM

A local mini claims CRM built for the [ERISA Recovery developer challenge](https://github.com/ERISA-Recovery/erisa-dev-challenge). It imports hospital CSVs, prioritizes claims by appeal deadline and outstanding balance, records work and corrections, tracks payments, and summarizes recovery. All bundled records are fictional.

## Start with sample data

Requires Python 3.10+ and Node.js 20+. From the repository root:

```sh
cp .env.example .env
python3 -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements.txt
python backend/seed.py
npm --prefix frontend install
```

Start the API and the frontend in separate terminals:

```sh
. .venv/bin/activate
uvicorn app:app --app-dir backend --host 127.0.0.1 --port 8000 --no-access-log
```

```sh
npm --prefix frontend run dev
```

Open http://localhost:5173 and sign in with `analyst` / `change-me-local` (or the values in `.env`). The database starts empty on first run; the seed imports the files in dependency order. It reports rejected rows and can be rerun safely. To reset the demo, stop the server and delete `claims.db`. In the app, import new CSVs in order: accounts, claims, payments, then activities. Each import reports accepted, unchanged, rejected and warning rows; fix and re-import rejected rows. No files are uploaded to GitHub by the app.

## AI summaries

Set `LLM_BASE_URL`, `LLM_MODEL`, and `LLM_API_KEY` in `.env` for any server implementing the OpenAI Chat Completions API, then restart the API. For example, start Ollama locally and pull your chosen model; the example configuration uses `http://localhost:11434/v1`. The app remains usable if the model server is unavailable. Claim summaries send history, including free-text notes, to the configured model server; use a trusted server appropriate for sensitive data. Dashboard summaries send aggregate data. AI output is advisory and may be wrong.

## Tests

```sh
. .venv/bin/activate
pytest -q backend/tests
npm --prefix frontend run build
```

## How it works and boundaries

Claims are matched by hospital and normalized claim number. Numeric leading zeroes are treated as padding; alphanumeric numbers are retained. Imported claim versions are ordered by `created_at`; stale versions do not replace newer ones. Payment references are normalized and deduplicated within a claim, while conflicting duplicate references are rejected. CSV rows are validated independently and errors are reported without echoing patient data. Missing denial-received dates produce an unknown deadline, never an invented one. Activities have no source ID, so identical source rows are treated as duplicates. See [DECISIONS.md](DECISIONS.md) for data findings, assumptions and tradeoffs.

The dashboard sums recorded payments, not promises in notes. The app displays a claim as paid only when recorded payments cover a positive expected amount; a source `Paid` label without sufficient evidence is flagged. A final denial can be reopened only with an explanation, and status changes and previous activity text are retained in history. Amounts are stored as integer cents. Imported historical authors remain attributed as supplied; new work is attributed to the signed-in account.

This is a local demonstration, not a deployment for real patient information. The single configured account, local SQLite database, development credentials and session secret are not a production identity or security system. Use individual accounts and a managed identity provider, strong secrets, TLS and secure cookies, access controls, protected storage, operational monitoring, and an appropriate privacy/security review before production. Do not commit `.env`, database files, or real patient data. The sample contains fictional identifiers in notes and should still be handled carefully.
