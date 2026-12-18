"""Running behind a reverse proxy: URL prefix header and reverse proxy authentication."""

from fastapi.testclient import TestClient

from grocy.app import create_app
from grocy.config import load_config


def test_base_path_header(tmp_path):
    cfg = load_config(data_path=str(tmp_path), base_path_header="X-Ingress-Path")
    with TestClient(create_app(cfg)) as c:
        headers = {"X-Ingress-Path": "/api/hassio_ingress/abc123"}
        r = c.get("/stockoverview", headers=headers, follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == "/api/hassio_ingress/abc123/login"

        r = c.post("/login", data={"username": "admin", "password": "admin"}, headers=headers, follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"] == "/api/hassio_ingress/abc123/stockoverview"

        page = c.get("/stockoverview", headers=headers).text
        assert 'href="/api/hassio_ingress/abc123/purchase"' in page
        assert 'href="/api/hassio_ingress/abc123/static/grocy.css"' in page

        # Without the header, links stay at the root
        assert 'href="/purchase"' in c.get("/stockoverview").text


def test_invalid_base_path_is_ignored(tmp_path):
    cfg = load_config(data_path=str(tmp_path), base_path_header="X-Ingress-Path")
    with TestClient(create_app(cfg)) as c:
        r = c.get("/stockoverview", headers={"X-Ingress-Path": '/x"><script>'}, follow_redirects=False)
        assert r.headers["location"] == "/login"


def test_reverse_proxy_auth(tmp_path):
    cfg = load_config(data_path=str(tmp_path), reverse_proxy_auth_header="Remote-User")
    with TestClient(create_app(cfg)) as c:
        assert c.get("/stockoverview", follow_redirects=False).status_code == 302
        assert c.get("/api/system/info").status_code == 401

        r = c.get("/stockoverview", headers={"Remote-User": "admin"})
        assert r.status_code == 200
        assert "Logout (admin)" in r.text

        # Unknown users are created on first use
        r = c.get("/api/user", headers={"Remote-User": "homeassistant"})
        assert r.status_code == 200
        assert r.json()[0]["username"] == "homeassistant"


def test_entry_page(tmp_path):
    cfg = load_config(data_path=str(tmp_path), entry_page="shoppinglist", disable_auth=True)
    with TestClient(create_app(cfg)) as c:
        r = c.get("/", follow_redirects=False)
        assert r.headers["location"] == "/shoppinglist"
