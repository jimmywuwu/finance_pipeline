import os

import pytest

from fp.config import Config, endpoint_of


def test_pasted_newlines_are_removed_everywhere(monkeypatch):
    for k in ("FP_STORE", "S3_ENDPOINT", "SEC_USER_AGENT", "FRED_API_KEY", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, {"FP_STORE": "s3://b", "S3_ENDPOINT": "https://h.example"}.get(k, "x") + "\r\n")
    assert Config.from_env() == Config("s3://b", "https://h.example", "x", "x")
    assert os.environ["AWS_ACCESS_KEY_ID"] == os.environ["AWS_SECRET_ACCESS_KEY"] == "x"


@pytest.mark.parametrize("given", ["https://h.example", "https://h.example/", "https://h.example/finance-lake", "h.example"])
def test_endpoint_is_reduced_to_the_host(given):
    assert endpoint_of(given) == "https://h.example"


def test_local_endpoint_and_none():
    assert endpoint_of("http://127.0.0.1:9000") == "http://127.0.0.1:9000" and endpoint_of("") is None
