"""Manual Raggle Streamable HTTP release entry point."""

import argparse
import json
import os
import sys
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import psycopg
from psycopg.conninfo import conninfo_to_dict

from raggle import mcp
from raggle.embeddings import configured_provider
from raggle.settings import setting

HOST = "127.0.0.1"


def check():
    for key in ("DSN", "CONSUMER", "PURPOSE", "MCP_BEARER"):
        if not setting(key, "").strip():
            raise ValueError(f"missing RAGGLE_{key}")
    if any(os.getenv(key) for key in ("FLYWAY_USER", "FLYWAY_PASSWORD", "RAGGLE_TEST_DSN")):
        raise ValueError("remove migration and test credentials")
    port = setting("MCP_PORT", "8000")
    if not port.isascii() or not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
        raise ValueError("invalid RAGGLE_MCP_PORT")
    try:
        conninfo_to_dict(setting("DSN"))
    except psycopg.Error:
        raise ValueError("invalid RAGGLE_DSN") from None
    if any(setting(k) for k in ("EMBED_BASE_URL", "EMBED_MODEL", "EMBED_DIMENSIONS", "EMBED_API_KEY")):
        try:
            provider = configured_provider()
            if not provider or not provider.model.strip() or provider.dimensions < 1:
                raise ValueError
            url = urlsplit(provider.base_url)
            if (url.scheme not in ("https", "http") or not url.hostname or url.port == 0
                    or url.username is not None or url.query or url.fragment
                    or any(char.isspace() for char in provider.base_url)):
                raise ValueError
        except ValueError:
            raise ValueError("invalid RAGGLE_EMBED settings") from None
    # Build the real ASGI application without opening a socket or querying PostgreSQL.
    mcp.create_http_app(setting("DSN"), consumer=setting("CONSUMER"),
                        purpose=setting("PURPOSE"), bearer=setting("MCP_BEARER"))
    return int(port)


def health(port):
    request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "raggle-health", "version": "1"},
    }}
    connection = HTTPConnection(HOST, port, timeout=5)
    try:
        connection.request("POST", "/mcp", json.dumps(request), {
            "Authorization": "Bearer " + setting("MCP_BEARER"),
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        })
        response = connection.getresponse()
        if response.status != 200:
            return False
        data = json.loads(response.read(65536))
        return (data["jsonrpc"] == "2.0" and data["id"] == 1 and "error" not in data
                and data["result"]["serverInfo"]["name"] == "Raggle")
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        return False
    finally:
        connection.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "serve", "health"])
    action = parser.parse_args(argv).action
    try:
        port = check()
    except ValueError as error:
        parser.error(str(error))
    if action == "serve":
        mcp.main(["--transport", "streamable-http", "--host", HOST, "--port", str(port)])
    elif action == "health":
        if not health(port):
            raise SystemExit("MCP initialize failed")
        print("MCP initialize OK")
    else:
        print("Offline configuration OK")


if __name__ == "__main__":
    main()
