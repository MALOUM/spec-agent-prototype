"""Crée les buckets S3 s'ils manquent : celui de l'agent et celui de Langfuse. Rejouable."""

import os
import sys
import time

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

client = boto3.client(
    "s3",
    endpoint_url=os.environ["S3_ENDPOINT_URL"],
    region_name=os.environ.get("AWS_REGION", "us-east-1"),
    config=Config(s3={"addressing_style": "path"}, connect_timeout=3, retries={"max_attempts": 1}),
)
buckets = sys.argv[1:]
deadline = time.monotonic() + 120
while True:
    try:
        existing = {bucket["Name"] for bucket in client.list_buckets().get("Buckets", [])}
        break
    except (BotoCoreError, ClientError) as exc:
        if time.monotonic() > deadline:
            sys.exit(f"S3 injoignable : {exc}")
        time.sleep(2)
for bucket in buckets:
    if bucket in existing:
        print(f"bucket {bucket} déjà présent")
    else:
        client.create_bucket(Bucket=bucket)
        print(f"bucket {bucket} créé")
