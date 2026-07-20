"""Read-only catalog API tests; PostgreSQL calls are monkeypatched."""

from fastapi.testclient import TestClient

from puppy_bench import catalog_api

client = TestClient(catalog_api.app)


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_stats(monkeypatch):
    monkeypatch.setattr(catalog_api, "catalog_stats", lambda: {"good_pull_requests": 7})
    assert client.get("/v1/stats").json() == {"good_pull_requests": 7}


def test_list_prs(monkeypatch):
    calls = []

    def fake_list(table, **kwargs):
        calls.append((table, kwargs))
        return [{"repo_full_name": "o/r", "pr_number": 12}]

    monkeypatch.setattr(catalog_api, "list_rows", fake_list)
    response = client.get("/v1/prs?status=good&limit=10&offset=2")
    assert response.status_code == 200
    assert response.json()[0]["pr_number"] == 12
    assert calls == [("pull_requests", {"status": "good", "limit": 10, "offset": 2})]


def test_random_pr_404(monkeypatch):
    monkeypatch.setattr(catalog_api, "random_good_pr", lambda seed: None)
    response = client.get("/v1/prs/random?seed=3")
    assert response.status_code == 404


def test_random_pr(monkeypatch):
    monkeypatch.setattr(
        catalog_api, "random_good_pr", lambda seed: {"pr_number": 99, "seed": seed}
    )
    assert client.get("/v1/prs/random?seed=42").json() == {
        "pr_number": 99,
        "seed": 42,
    }
