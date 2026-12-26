"""Web pages must not be able to read the vault through the local API."""
import pytest

import engine
import local_guard


@pytest.fixture(scope="module")
def client(engine_instance):
    from fastapi.testclient import TestClient

    return TestClient(engine.create_app(engine_instance), base_url="http://127.0.0.1:8765")


@pytest.mark.parametrize("origin", [
    "https://evil.example", "null", "http://localhost.evil.example", "http://127.0.0.1.evil.example",
    "https://evil.example/http://localhost", "file://", "http://[bad", "",
])
def test_pages_from_other_sites_are_refused(client, origin):
    for call in (client.get("/vault/graph", headers={"Origin": origin}),
                 client.post("/search", json={"query": "secret"}, headers={"Origin": origin}),
                 client.post("/admin/cleanup", headers={"Origin": origin}),
                 client.options("/search", headers={"Origin": origin, "Access-Control-Request-Method": "POST"})):
        assert call.status_code == 403
        assert "access-control-allow-origin" not in call.headers


def test_a_website_cannot_point_its_own_name_at_this_machine(client):
    assert client.get("/health", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/health", headers={"Host": "localhost:8765"}).status_code == 200


def test_programs_and_local_pages_still_work(client):
    assert client.get("/health").status_code == 200
    page = client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert page.status_code == 200
    assert page.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_extra_names_can_be_allowed(monkeypatch):
    monkeypatch.setenv("OMNI_ALLOWED_ORIGINS", "https://my.page/")
    monkeypatch.setenv("OMNI_ALLOWED_HOSTS", "nas.local")
    assert local_guard.allowed_origin("https://my.page") and not local_guard.allowed_origin("https://my.page.evil")
    assert local_guard.allowed_host("nas.local:8766") and not local_guard.allowed_host("evil.nas.local")
