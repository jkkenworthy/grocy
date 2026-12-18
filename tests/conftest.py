import pytest
from fastapi.testclient import TestClient

from grocy.app import create_app
from grocy.config import load_config


@pytest.fixture()
def cfg(tmp_path):
    return load_config(data_path=str(tmp_path))


@pytest.fixture()
def client(cfg):
    app = create_app(cfg)
    with TestClient(app) as c:
        r = c.post("/login", data={"username": "admin", "password": "admin"}, follow_redirects=False)
        assert r.status_code == 303
        yield c


@pytest.fixture()
def api_client(cfg, client):
    """A client authenticated with an API key instead of a session cookie."""
    client.post("/manageapikeys/new", data={"description": "test"})
    from grocy.app import open_db

    db = open_db(cfg)
    key = db.scalar("SELECT api_key FROM api_keys ORDER BY id DESC LIMIT 1")
    db.close()
    c = TestClient(client.app, headers={cfg.api_key_header_name: key})
    return c


def default_ids(client):
    """IDs of the default location and quantity unit created by the migrations."""
    loc = client.get("/api/objects/locations", params={"order": "id"}).json()[0]["id"]
    qu = client.get("/api/objects/quantity_units", params={"query[]": "name=Piece"}).json()[0]["id"]
    return loc, qu


def make_product(client, name="Milk", **extra):
    loc, qu = default_ids(client)
    body = {"name": name, "location_id": loc, "qu_id_purchase": qu, "qu_id_stock": qu, "qu_id_consume": qu, "qu_id_price": qu}
    body.update(extra)
    r = client.post("/api/objects/products", json=body)
    assert r.status_code == 200, r.text
    return r.json()["created_object_id"]
