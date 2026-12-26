"""Runtime configuration, read only from the environment (the platform passes it as job env vars)."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    store: str  # local directory or s3://bucket[/prefix]
    s3_endpoint: str | None
    sec_user_agent: str | None  # SEC asks automated clients to identify themselves with a contact address
    fred_api_key: str | None = None

    @staticmethod
    def from_env() -> "Config":
        return Config(
            store=os.environ.get("FP_STORE", "./lake"),
            s3_endpoint=os.environ.get("S3_ENDPOINT") or None,
            sec_user_agent=os.environ.get("SEC_USER_AGENT") or None,
            fred_api_key=os.environ.get("FRED_API_KEY", "").strip() or None,
        )


def platform_context() -> dict:
    """Where this run executes (dataplatform injects DP_* into python jobs)."""
    keys = ("DP_INSTANCE_ID", "DP_JOB_ID", "DP_JOB_VERSION", "DP_WORKLOAD")
    return {k.lower(): os.environ[k] for k in keys if os.environ.get(k)}
