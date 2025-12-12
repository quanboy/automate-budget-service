# automate-budget-service

This small service processes budget transaction files stored in a GCS bucket.
It parses plain text lines with the format `<amount> <category>` and inserts parsed rows into BigQuery.

Quick start (local):

1. Create and activate a Python virtual environment:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

2. Run locally:

```powershell
python main.py
```

3. Test a CloudEvent or raw Storage event:

```bash
curl -X POST http://localhost:8080/ -H "Content-Type: application/json" -d '{"bucket":"my-bucket", "name": "transactions.txt"}'
```

## Notes
- The repo ignores `.venv/`, `__pycache__`, and common local temporary files via `.gitignore`.
- Add your Cloud credentials via `GOOGLE_APPLICATION_CREDENTIALS` for local testing, or use Cloud Run with a service account.
