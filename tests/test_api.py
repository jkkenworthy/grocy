from datetime import date, timedelta

from conftest import default_ids, make_product


def test_unauthenticated_requests_are_rejected(cfg):
    from fastapi.testclient import TestClient

    from grocy.app import create_app

    with TestClient(create_app(cfg)) as c:
        assert c.get("/api/stock").status_code == 401
        r = c.get("/stockoverview", follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"].endswith("/login")
        assert c.post("/login", data={"username": "admin", "password": "wrong"}).status_code == 401


def test_api_key_auth(api_client):
    assert api_client.get("/api/system/info").status_code == 200
    assert api_client.get("/api/user").json()[0]["username"] == "admin"


def test_default_master_data(client):
    qus = client.get("/api/objects/quantity_units", params={"order": "id"}).json()
    assert [q["name"] for q in qus] == ["Piece", "Pack"]
    assert client.get("/api/objects/locations").json()[0]["name"] == "Fridge"
    assert client.get("/api/objects/shopping_lists/1").json()["name"] == "Shopping list"


def test_generic_crud_and_query(client):
    pid = make_product(client, "Apples")
    make_product(client, "Bananas")
    r = client.get("/api/objects/products", params={"query[]": "name~App"})
    assert [p["name"] for p in r.json()] == ["Apples"]
    r = client.get("/api/objects/products", params={"order": "name:desc", "limit": 1})
    assert [p["name"] for p in r.json()] == ["Bananas"]
    assert client.put(f"/api/objects/products/{pid}", json={"description": "<script>x</script><b>red</b>"}).status_code == 204
    assert client.get(f"/api/objects/products/{pid}").json()["description"] == "<b>red</b>"
    assert client.get("/api/objects/products", params={"query[]": "nope=1"}).status_code == 400
    assert client.get("/api/objects/not_a_table").status_code == 400
    assert client.post("/api/objects/products", content="x", headers={"Content-Type": "text/plain"}).status_code == 400
    assert client.delete(f"/api/objects/products/{pid}").status_code == 204
    assert client.get(f"/api/objects/products/{pid}").status_code == 404


def test_purchase_consume_and_undo(client):
    pid = make_product(client, default_best_before_days=7)
    r = client.post(f"/api/stock/products/{pid}/add", json={"amount": 5, "price": 1.5})
    assert r.status_code == 200, r.text
    assert r.json()[0]["transaction_type"] == "purchase"
    details = client.get(f"/api/stock/products/{pid}").json()
    assert details["stock_amount"] == 5
    assert details["next_due_date"] == (date.today() + timedelta(days=7)).isoformat()
    assert details["last_price"] == 1.5

    r = client.post(f"/api/stock/products/{pid}/consume", json={"amount": 2})
    assert r.status_code == 200
    tid = r.json()[0]["transaction_id"]
    assert client.get(f"/api/stock/products/{pid}").json()["stock_amount"] == 3

    too_much = client.post(f"/api/stock/products/{pid}/consume", json={"amount": 10})
    assert too_much.status_code == 400 and "cannot be" in too_much.json()["error_message"]

    assert client.post(f"/api/stock/transactions/{tid}/undo").status_code == 204
    assert client.get(f"/api/stock/products/{pid}").json()["stock_amount"] == 5
    assert client.post(f"/api/stock/transactions/{tid}/undo").status_code == 400


def test_open_and_transfer(client):
    pid = make_product(client, default_best_before_days=30, default_best_before_days_after_open=2)
    freezer = client.post("/api/objects/locations", json={"name": "Freezer", "is_freezer": 1}).json()["created_object_id"]
    client.post(f"/api/stock/products/{pid}/add", json={"amount": 4})
    assert client.post(f"/api/stock/products/{pid}/open", json={"amount": 1}).status_code == 200
    d = client.get(f"/api/stock/products/{pid}").json()
    assert d["stock_amount"] == 4 and d["stock_amount_opened"] == 1
    entries = client.get(f"/api/stock/products/{pid}/entries").json()
    assert sorted(e["amount"] for e in entries) == [1, 3]

    loc, _ = default_ids(client)
    r = client.post(f"/api/stock/products/{pid}/transfer", json={"amount": 2, "location_id_from": loc, "location_id_to": freezer})
    assert r.status_code == 200, r.text
    locations = {l["location_id"]: l["amount"] for l in client.get(f"/api/stock/products/{pid}/locations").json()}
    assert locations == {loc: 2, freezer: 2}


def test_inventory(client):
    pid = make_product(client)
    client.post(f"/api/stock/products/{pid}/inventory", json={"new_amount": 3})
    assert client.get(f"/api/stock/products/{pid}").json()["stock_amount"] == 3
    client.post(f"/api/stock/products/{pid}/inventory", json={"new_amount": 1})
    assert client.get(f"/api/stock/products/{pid}").json()["stock_amount"] == 1
    assert client.post(f"/api/stock/products/{pid}/inventory", json={"new_amount": 1}).status_code == 400


def test_barcodes_and_grocycode(client):
    pid = make_product(client)
    client.post("/api/objects/product_barcodes", json={"product_id": pid, "barcode": "4001234"})
    assert client.get("/api/stock/products/by-barcode/4001234").json()["product"]["id"] == pid
    assert client.post("/api/stock/products/by-barcode/4001234/add", json={"amount": 2}).status_code == 200
    assert client.get(f"/api/stock/products/by-barcode/grcy:p:{pid}").json()["stock_amount"] == 2
    assert client.get("/api/stock/products/by-barcode/unknown").status_code == 400


def test_shopping_list(client):
    pid = make_product(client, min_stock_amount=3)
    client.post("/api/stock/shoppinglist/add-missing-products", json={"list_id": 1})
    items = client.get("/api/objects/shopping_list").json()
    assert len(items) == 1 and items[0]["amount"] == 3
    client.post("/api/stock/shoppinglist/remove-product", json={"product_id": pid, "product_amount": 1})
    assert client.get("/api/objects/shopping_list").json()[0]["amount"] == 2
    new_list = client.post("/api/stock/shoppinglist/copy", json={"list_id": 1}).json()["created_object_id"]
    assert len(client.get("/api/objects/shopping_list", params={"query[]": f"shopping_list_id={new_list}"}).json()) == 1
    client.post("/api/stock/shoppinglist/clear", json={"list_id": 1})
    assert len(client.get("/api/objects/shopping_list", params={"query[]": "shopping_list_id=1"}).json()) == 0


def test_volatile(client):
    pid = make_product(client, min_stock_amount=5)
    client.post(f"/api/stock/products/{pid}/add", json={"amount": 1, "best_before_date": "2000-01-01"})
    v = client.get("/api/stock/volatile").json()
    assert [p["product_id"] for p in v["overdue_products"]] == [pid]
    assert [p["id"] for p in v["missing_products"]] == [pid]


def test_chores_batteries_tasks(client):
    chore = client.post("/api/objects/chores", json={"name": "Vacuum", "period_type": "daily", "period_interval": 1}).json()["created_object_id"]
    r = client.post(f"/api/chores/{chore}/execute", json={})
    assert r.status_code == 200, r.text
    details = client.get(f"/api/chores/{chore}").json()
    assert details["tracked_count"] == 1
    assert client.post(f"/api/chores/executions/{r.json()['id']}/undo").status_code == 204
    assert client.get(f"/api/chores/{chore}").json()["tracked_count"] == 0

    bat = client.post("/api/objects/batteries", json={"name": "Remote", "charge_interval_days": 30}).json()["created_object_id"]
    assert client.post(f"/api/batteries/{bat}/charge", json={}).status_code == 200
    assert client.get(f"/api/batteries/{bat}").json()["charge_cycles_count"] == 1

    task = client.post("/api/objects/tasks", json={"name": "Taxes"}).json()["created_object_id"]
    assert client.post(f"/api/tasks/{task}/complete", json={}).status_code == 204
    assert client.get(f"/api/objects/tasks/{task}").json()["done"] == 1
    assert client.post(f"/api/tasks/{task}/undo").status_code == 204


def test_recipes(client):
    flour = make_product(client, "Flour")
    client.post(f"/api/stock/products/{flour}/add", json={"amount": 10})
    recipe = client.post("/api/objects/recipes", json={"name": "Bread", "base_servings": 1, "desired_servings": 1}).json()["created_object_id"]
    _, qu = default_ids(client)
    r = client.post("/api/objects/recipes_pos", json={"recipe_id": recipe, "product_id": flour, "amount": 4, "qu_id": qu})
    assert r.status_code == 200, r.text
    f = client.get(f"/api/recipes/{recipe}/fulfillment").json()
    assert f["need_fulfilled"] == 1
    assert client.post(f"/api/recipes/{recipe}/consume").status_code == 204
    assert client.get(f"/api/stock/products/{flour}").json()["stock_amount"] == 6
    copy = client.post(f"/api/recipes/{recipe}/copy").json()["created_object_id"]
    assert client.get(f"/api/objects/recipes/{copy}").json()["name"] == "Copy of Bread"


def test_users_and_settings(client):
    assert client.post("/api/users", json={"username": "bob", "password": "pw"}).status_code == 204
    users = client.get("/api/users").json()
    assert {u["username"] for u in users} == {"admin", "bob"}
    assert client.put("/api/user/settings/stock_due_soon_days", json={"value": "9"}).status_code == 204
    assert client.get("/api/user/settings/stock_due_soon_days").json()["value"] == "9"
    assert client.get("/api/user/settings").json()["stock_due_soon_days"] == "9"


def test_permissions_enforced(cfg, client):
    from fastapi.testclient import TestClient

    client.post("/api/users", json={"username": "viewer", "password": "pw"})
    from grocy.app import open_db

    db = open_db(cfg)
    uid = db.scalar("SELECT id FROM users WHERE username = 'viewer'")
    db.execute("DELETE FROM user_permissions WHERE user_id = ?", (uid,))
    db.close()
    with TestClient(client.app) as c:
        c.post("/login", data={"username": "viewer", "password": "pw"})
        r = c.post("/api/objects/products", json={"name": "x"})
        assert r.status_code == 403
        assert "Permission missing" in r.json()["error_message"]


def test_calendar_ical(client):
    pid = make_product(client)
    client.post(f"/api/stock/products/{pid}/add", json={"amount": 1, "best_before_date": "2030-05-01"})
    r = client.get("/api/calendar/ical")
    assert r.status_code == 200 and "DTSTART;VALUE=DATE:20300501" in r.text
    link = client.get("/api/calendar/ical/sharing-link").json()["url"]
    assert "secret=" in link


def test_files(client):
    import base64

    name = base64.b64encode(b"pic.png").decode()
    assert client.put(f"/api/files/productpictures/{name}", content=b"PNGDATA").status_code == 204
    assert client.get(f"/api/files/productpictures/{name}").content == b"PNGDATA"
    bad = base64.b64encode(b"../evil").decode()
    assert client.put(f"/api/files/productpictures/{bad}", content=b"x").status_code == 400
