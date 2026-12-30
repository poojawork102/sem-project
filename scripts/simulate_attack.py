"""Generate portal-like traffic to demonstrate normal, duplicate, and flood signals."""
import argparse
import os
import time

import httpx

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8000/v1/submissions")
parser.add_argument("--count", type=int, default=10)
parser.add_argument("--attack", action="store_true")
parser.add_argument("--api-key", default=os.environ.get("SUBMISSIONS_API_KEY", ""), help="X-API-Key for /v1/submissions (defaults to $SUBMISSIONS_API_KEY)")
args = parser.parse_args()
headers = {"X-API-Key": args.api_key} if args.api_key else {}
# --attack simulates a DATA SHUFFLING attacker: a new name and email every time, but the same
# phone, date of birth and statement re-used, all from one IP. Rules catch it; the ML models learn it.
SHUFFLED = {
    "program": "BTech Computer Science",
    "phone": "9123456780",
    "date_of_birth": "2005-05-05",
    "city": "Pune",
    "statement": "I want to study computer science because I love building secure software systems.",
}
for i in range(args.count):
    ip = "203.0.113.9" if args.attack else f"198.51.100.{i % 50 + 1}"
    if args.attack:
        body = {"full_name": f"Shuffle Bot{'x' * i} Kumar", "email": f"shuffle{i}@example.com", "ip_address": ip, "payload": dict(SHUFFLED)}
    else:
        body = {"full_name": f"Student {i}", "email": f"student{i}@example.com", "ip_address": ip,
                "payload": {**SHUFFLED, "phone": f"98000000{i:02d}", "date_of_birth": f"2004-02-{i % 27 + 1:02d}",
                            "statement": f"Unique statement {i}: I am interested in topic number {i * 17} for my studies."}}
    response = httpx.post(args.url, json=body, headers=headers, timeout=5)
    print(response.status_code, response.json())
    time.sleep(0.05)
