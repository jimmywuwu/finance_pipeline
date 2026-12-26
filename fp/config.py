"""Runtime configuration, read only from the environment (the platform passes it as job env vars)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit


SETTINGS = ("FP_STORE", "S3_ENDPOINT", "SEC_USER_AGENT", "FRED_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_DEFAULT_REGION")


def clean_environment() -> None:
    """Pasted secrets often end in a newline, which breaks URLs and signatures. boto3 and DuckDB read the AWS_* ones
    themselves, so they are cleaned in place."""
    for k in SETTINGS:
        if k in os.environ:
            os.environ[k] = os.environ[k].strip()


def endpoint_of(value: str | None) -> str | None:
    """scheme://host of an S3 endpoint. Cloudflare also shows it with the bucket appended, which would end up in every key."""
    if not value:
        return None
    u = urlsplit(value if "://" in value else f"https://{value}")
    return f"{u.scheme}://{u.netloc}"


@dataclass(frozen=True)
class Config:
    store: str  # local directory or s3://bucket[/prefix]
    s3_endpoint: str | None
    sec_user_agent: str | None  # SEC asks automated clients to identify themselves with a contact address
    fred_api_key: str | None = None

    @staticmethod
    def from_env() -> "Config":
        clean_environment()
        return Config(
            store=os.environ.get("FP_STORE", "./lake"),
            s3_endpoint=endpoint_of(os.environ.get("S3_ENDPOINT")),
            sec_user_agent=os.environ.get("SEC_USER_AGENT") or None,
            fred_api_key=os.environ.get("FRED_API_KEY") or None,
        )


def platform_context() -> dict:
    """Where this run executes (dataplatform injects DP_* into python jobs)."""
    keys = ("DP_INSTANCE_ID", "DP_JOB_ID", "DP_JOB_VERSION", "DP_WORKLOAD")
    return {k.lower(): os.environ[k] for k in keys if os.environ.get(k)}
