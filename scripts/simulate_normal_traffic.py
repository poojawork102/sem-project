"""Create approved-looking traffic needed to train the Isolation Forest baseline."""
import argparse
import os

import httpx
from faker import Faker

parser = argparse.ArgumentParser()
parser.add_argument("--url", default="http://127.0.0.1:8000/v1/submissions")
parser.add_argument("--count", type=int, default=25)
parser.add_argument("--api-key", default=os.environ.get("SUBMISSIONS_API_KEY", ""), help="X-API-Key for /v1/submissions (defaults to $SUBMISSIONS_API_KEY)")
args = parser.parse_args()
headers = {"X-API-Key": args.api_key} if args.api_key else {}
# Faker gives realistic, dissimilar names; 'Normal Student N' names were ~94% similar to each
# other and polluted the Isolation Forest baseline with duplicate-name scores.
fake = Faker("en_IN")
PROGRAMS = [
    "BTech Computer Science", "BSc Data Science", "BBA Business Administration",
    "BA Psychology", "BTech Cybersecurity", "BDes Interaction Design",
]
for i in range(args.count):
    name = fake.name()
    # Full realistic payload: unique phone, date of birth and statement, so the baseline the models
    # learn from contains NO data-shuffling signals (and the admin program charts are populated).
    body = {
        "full_name": name,
        "email": f"{name.lower().replace(' ', '.')}.{i}@gmail.com",
        "ip_address": f"198.51.{i // 250}.{i % 250 + 1}",
        "payload": {
            "program": PROGRAMS[i % len(PROGRAMS)],
            "phone": f"9{fake.numerify('#########')}",
            "date_of_birth": fake.date_of_birth(minimum_age=17, maximum_age=24).isoformat(),
            "city": fake.city(),
            "statement": fake.paragraph(nb_sentences=4),
        },
    }
    response = httpx.post(args.url, json=body, headers=headers, timeout=5)
    print(response.status_code, response.json().get("action"))
