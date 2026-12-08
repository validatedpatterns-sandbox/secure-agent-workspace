import pytest

from app import create_app


@pytest.fixture
def client():
    app = create_app()
    app.config["TESTING"] = True
    return app.test_client()


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_version(client):
    response = client.get("/api/version")
    assert response.status_code == 200
    assert "version" in response.get_json()


def test_index_shows_empty_state(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"Kudos Board" in response.data
    assert b"No kudos yet." in response.data
