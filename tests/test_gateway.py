import os

os.environ["MCP_API_KEY"] = "test-key"  # read by main at import

import pytest
from fastapi.testclient import TestClient

import main

INIT = {
    "jsonrpc": "2.0",
    "method": "initialize",
    "id": 0,
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1.0"},
    },
}
ACCEPT = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
BACKEND_IP = {"X-Forwarded-For": "10.0.0.1"}


@pytest.fixture(scope="module")
def app_client():
    # The MCP session manager can only be started once per process.
    with TestClient(main.app) as c:
        yield c


@pytest.fixture
def client(app_client, monkeypatch):
    monkeypatch.setattr(main, "_MAX_REQUESTS", 3)
    monkeypatch.setattr(main, "_API_KEY_MAX_REQUESTS", 20)
    main._RATE_LIMIT_STORE.clear()
    yield app_client
    main._RATE_LIMIT_STORE.clear()


def post(client, key=None, ip=BACKEND_IP):
    headers = {**ACCEPT, **ip}
    if key is not None:
        headers["X-API-Key"] = key
    return client.post("/mcp", json=INIT, headers=headers)


def test_valid_key_is_not_held_to_the_per_ip_limit(client):
    # Far more than the per-IP limit (3), all from the backend's one IP.
    for _ in range(15):
        assert post(client, key="test-key").status_code == 200


def test_valid_key_has_its_own_ceiling(client):
    for _ in range(20):
        assert post(client, key="test-key").status_code == 200

    refused = post(client, key="test-key")

    assert refused.status_code == 429
    assert "20 requests per hour" in refused.json()["message"]


def test_key_ceiling_is_shared_across_ips(client):
    for i in range(20):
        assert post(client, key="test-key", ip={"X-Forwarded-For": f"10.0.1.{i}"}).status_code == 200

    assert post(client, key="test-key", ip={"X-Forwarded-For": "10.0.2.1"}).status_code == 429


@pytest.mark.parametrize("key", [None, "wrong-key"])
def test_unauthenticated_callers_keep_the_per_ip_limit(client, key):
    for _ in range(3):
        assert post(client, key=key).status_code == 401

    refused = post(client, key=key)

    assert refused.status_code == 429
    assert "3 requests per hour" in refused.json()["message"]


def test_unauthenticated_traffic_does_not_block_the_backend(client):
    # Someone without the key exhausts the limit on the backend's own IP.
    for _ in range(4):
        post(client, key=None)
    assert post(client, key=None).status_code == 429

    assert post(client, key="test-key").status_code == 200


def test_backend_traffic_does_not_use_up_the_per_ip_limit(client):
    for _ in range(10):
        assert post(client, key="test-key").status_code == 200

    assert post(client, key=None).status_code == 401  # not 429


def test_per_ip_limit_is_per_ip(client):
    for _ in range(4):
        post(client, ip={"X-Forwarded-For": "1.1.1.1"})
    assert post(client, ip={"X-Forwarded-For": "1.1.1.1"}).status_code == 429

    assert post(client, ip={"X-Forwarded-For": "2.2.2.2"}).status_code == 401


def test_window_expires(client, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(main.time, "monotonic", lambda: now[0])
    for _ in range(3):
        post(client)
    assert post(client).status_code == 429

    now[0] += 3601
    assert post(client).status_code == 401


def test_key_not_configured_on_server_rejects_everyone(client, monkeypatch):
    monkeypatch.setattr(main, "MCP_API_KEY", None)

    assert post(client, key="anything").status_code == 401


def test_health_is_open(client):
    for _ in range(10):
        assert client.get("/health").status_code == 200
