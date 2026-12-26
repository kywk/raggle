import os

import pytest
from starlette.testclient import TestClient

import deploy


@pytest.fixture(autouse=True)
def synthetic(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("RAGGLE_", "FLYWAY_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("RAGGLE_DSN", "dbname=demo")
    monkeypatch.setenv("RAGGLE_CONSUMER", "demo")
    monkeypatch.setenv("RAGGLE_PURPOSE", "read")
    monkeypatch.setenv("RAGGLE_MCP_BEARER", "demo-token")


def test_check_and_serve(monkeypatch):
    monkeypatch.setattr(deploy.psycopg, "connect", lambda *a, **kw: pytest.fail("DB"))
    monkeypatch.setattr(deploy, "HTTPConnection", lambda *a, **kw: pytest.fail("HTTP"))
    calls = []
    monkeypatch.setattr(deploy.mcp, "main", calls.append)
    deploy.main(["check"])
    assert not calls
    monkeypatch.setenv("RAGGLE_MCP_PORT", "8111")
    deploy.main(["serve"])
    assert calls == [["--transport", "streamable-http", "--host", "127.0.0.1", "--port", "8111"]]


@pytest.mark.parametrize("key,value", [
    ("RAGGLE_DSN", "invalid-secret"), ("RAGGLE_PURPOSE", " "),
    ("RAGGLE_MCP_PORT", "65536"), ("RAGGLE_MCP_BEARER", "invalid secret"),
    ("FLYWAY_PASSWORD", "hidden"), ("RAGGLE_EMBED_DIMENSIONS", "32"),
])
def test_invalid(monkeypatch, key, value, capsys):
    monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit) as error:
        deploy.main(["serve"])
    assert error.value.code == 2
    output = capsys.readouterr().err
    assert "secret" not in output and "hidden" not in output


def test_initialize(monkeypatch):
    app = deploy.mcp.create_http_app("dbname=demo", consumer="demo", purpose="read", bearer="demo-token")
    with TestClient(app, base_url="http://localhost") as client:
        class InProcess:
            def request(self, method, path, body, headers):
                self.response = client.request(method, path, content=body, headers=headers)

            def getresponse(self):
                return self

            status = 200

            def read(self, size):
                assert self.response.status_code == 200
                return self.response.content[:size]

            def close(self):
                pass

        monkeypatch.setattr(deploy, "HTTPConnection", lambda *a, **kw: InProcess())
        deploy.main(["health"])
        monkeypatch.setattr(InProcess, "status", 401)
        with pytest.raises(SystemExit, match="initialize failed"):
            deploy.main(["health"])


def test_provider_config_without_requests(monkeypatch):
    monkeypatch.setenv("RAGGLE_EMBED_MODEL", "demo")
    monkeypatch.setenv("RAGGLE_EMBED_DIMENSIONS", "32")
    monkeypatch.setenv("RAGGLE_EMBED_BASE_URL", "https://")
    with pytest.raises(SystemExit):
        deploy.main(["check"])
    monkeypatch.setenv("RAGGLE_EMBED_BASE_URL", "https://example.invalid/v1")
    deploy.main(["check"])
