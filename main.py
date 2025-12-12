from flask import Flask, request
from google.cloud import storage, bigquery
import datetime
import uuid
import json
# (duplicate `storage` import removed; storage already imported above)
from google.api_core.exceptions import NotFound
from typing import Optional
import re
from pathlib import Path
app = Flask(__name__)


def extract_month_from_filename(fn: str) -> Optional[int]:
    """Return YYYYMM integer if a date-like segment is found in the filename stem.

    Recognizes formats like:
      - 'YYYY-MM-DD', 'YYYYMMDD'
      - 'YYYY-MM', 'YYYY_MM'
      - 'YYYYMM'
    Returns None when no date-like pattern is found.
    """
    if not fn:
        return None
    stem = Path(fn).stem
    patterns = [
        r"(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})",  # YYYY-MM-DD
        r"(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})",    # YYYYMMDD
        r"(?P<year>\d{4})[-_](?P<month>\d{2})",              # YYYY-MM or YYYY_MM
        r"(?P<year>\d{4})(?P<month>\d{2})",                 # YYYYMM
    ]
    for p in patterns:
        m = re.search(p, stem)
        if m:
            try:
                year = int(m.group("year"))
                month = int(m.group("month"))
                if 1 <= month <= 12:
                    return year * 100 + month
            except Exception:
                continue
    # If no numeric date-like pattern found, try to match month names, e.g.
    # 'NOVEMBER', 'november-2025', 'Nov_2024', etc.
    month_names = {
        'JAN': 1, 'JANUARY': 1,
        'FEB': 2, 'FEBRUARY': 2,
        'MAR': 3, 'MARCH': 3,
        'APR': 4, 'APRIL': 4,
        'MAY': 5,
        'JUN': 6, 'JUNE': 6,
        'JUL': 7, 'JULY': 7,
        'AUG': 8, 'AUGUST': 8,
        'SEP': 9, 'SEPTEMBER': 9, 'SEPT': 9,
        'OCT': 10, 'OCTOBER': 10,
        'NOV': 11, 'NOVEMBER': 11,
        'DEC': 12, 'DECEMBER': 12,
    }
    # Regex to capture month name optionally followed or preceded by a 4-digit year
    m = re.search(r"\b(?P<monthname>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?:[-_ ]?(?P<year>\d{4}))?\b", stem, flags=re.I)
    if m:
        monthname = m.group("monthname").upper()
        # Normalize to key in month_names (use first 3 or full if present)
        key = monthname if monthname in month_names else monthname[:3]
        month = month_names.get(key)
        year_group = m.group("year")
        year = int(year_group) if year_group else datetime.datetime.utcnow().year
        if month and 1 <= month <= 12:
            return year * 100 + month
    return None

# Reusable clients for GCS and BigQuery
storage_client = storage.Client()

def parse_line(line: str, filename: Optional[str] = None, bucket_name: Optional[str] = None) -> Optional[dict]:
    """
    Parse a line like '55 food' or '13.75 coffee'.

    Expected format per line:
      <amount> <category>

    Examples:
      '55 food'
      '13.75 coffee'
      '20 transport'
      '12.5 eating out'
    """
    original = line
    line = line.strip()

    # Skip empty lines
    if not line:
        print(f"Skipping empty line: '{original}'")
        return None

    # Split into two parts: amount + category (rest of the line)
    parts = line.split(maxsplit=1)
    if len(parts) != 2:
        print(f"Skipping malformed line (no category): '{original}'")
        return None

    amount_str, category = parts

    # Convert amount string to float
    try:
        amount = float(amount_str)
    except ValueError:
        print(f"Skipping malformed amount in line: '{original}'")
        return None


    # Use UTC now so the transaction month is consistent regardless of local TZ.
    now = datetime.datetime.utcnow()
    today = now.date()
    # Store month in YYYYMM numeric format (e.g. 202501 for Jan 2025)
    transaction_mo_val = int(now.strftime("%Y%m"))

    return {
        "transaction_id": str(uuid.uuid4()),
        "transaction_mo": transaction_mo_val,
        "amount": amount,
        "category": category,
        "source_image": None,
        "created_at": now.isoformat(),      # e.g. '2025-01-05T12:34:56.789Z'
        "date": today.isoformat(),         # e.g. '2025-01-05'
        "source_file": filename,
    }


def process_file(bucket_name: str, filename: str):
    """
    Given a bucket + filename:
      - download the text file
      - parse each line
      - insert rows into BigQuery
    """
    
    bq_client = bigquery.Client()

    print(f"Processing gs://{bucket_name}/{filename}")

    # Extract file-level month (YYYYMM) from filename if possible and use it
    # to map transactions in this file to a single month. This is useful when
    # filenames include dates like 'transactions-2025-11.txt' or '202511.csv'.
    file_month = extract_month_from_filename(filename)
    if file_month:
        print(f"Derived file month {file_month} from filename {filename}")

    # 1) Download file content from GCS
    bucket = storage_client.bucket(bucket_name)
    blob = bucket.blob(filename)

    try:
        content = blob.download_as_text()
    except NotFound:
        print(f"File not found: gs://{bucket_name}/{filename}", flush=True)
        return  # or raise, or handle how you like

    rows = []
    for line in content.splitlines():
        parsed = parse_line(line, filename, bucket_name)
        if parsed:
            # If we were able to extract a month from filename, use it for
            # all parsed rows in the file — this makes sense when files are
            # month-specific and you want all rows tagged with that month.
            if file_month:
                parsed["transaction_mo"] = file_month
            rows.append(parsed)

    if not rows:
        print("No valid transactions parsed from file.")
        return

    # 2) Insert into BigQuery
    # 🔴 IMPORTANT: replace YOUR_PROJECT_ID with your actual project id
    table_id = "automate-budget-keeping.personal_finance.transactions"

    errors = bq_client.insert_rows_json(table_id, rows)
    if errors:
        print("BigQuery insert errors:", errors)
    else:
        print(f"Inserted {len(rows)} rows from {filename}")
        print("Rows:", json.dumps(rows, indent=2))

@app.route("/", methods=["POST"])
def handle_eventarc():
    """
    HTTP endpoint called by Eventarc when a file is created in your bucket.
    It supports both:
      { "data": { "bucket": "...", "name": "..." } }  # CloudEvent-wrapped
    and:
      { "bucket": "...", "name": "..." }              # raw Storage object
    """
    event = request.get_json(silent=True) or {}
    print("Raw event:", json.dumps(event, indent=2), flush=True)

    # If there's a "data" field and it's a dict, use that, otherwise use the event itself
    if isinstance(event.get("data"), dict):
        data = event["data"]
    else:
        data = event

    bucket = data.get("bucket")
    name = data.get("name")

    print(f"Parsed bucket={bucket}, name={name}", flush=True)

    if not bucket or not name:
        print("ERROR: missing bucket or name in event", flush=True)
        return ("Bad Request: missing bucket or name", 400)

    process_file(bucket, name)
    return ("OK", 200)


def test_parse_line():
    test_lines = [
        "55 food",
        "13.75 coffee",
        "20 transport",
        "12.5 eating out",
        "invalid line",
        "30",
        "notanumber groceries",
        ""
    ]
    for line in test_lines:
        result = parse_line(line)
        print(f"Input: '{line}' => Parsed: {result}")
        # Validate that the month field is present for parsed results and is YYYYMM integer
        if result:
            tm = result.get("transaction_mo")
            assert isinstance(tm, int)
            assert 100000 <= tm <= 999912
            # Test that metadata is returned when passed
            meta_result = parse_line(line, filename="testfile.txt", bucket_name="test-bucket")
            assert meta_result is not None
            assert meta_result.get("source_file") == "testfile.txt"
            assert meta_result.get("source_bucket") == "test-bucket"
            # If filename carries a YYYYMM or similar, ensure we can extract it
            # using the module-level helper.
            fm = extract_month_from_filename("transactions-2025-11.txt")
            assert fm == 202511
            # 'NOVEMBER.txt' should map to current UTC year + 11
            utc_year = datetime.datetime.utcnow().year
            fm2 = extract_month_from_filename("NOVEMBER.txt")
            assert fm2 == utc_year * 100 + 11
            # 'november-2024.txt' should map to 202411
            fm3 = extract_month_from_filename("november-2024.txt")
            assert fm3 == 202411

# Optional: allow local testing with `python main.py`
if __name__ == "__main__":
    # This is ONLY for local testing; Cloud Run will use gunicorn instead.
    # test_parse_line()
    app.run(host="0.0.0.0", port=8080, debug=True)