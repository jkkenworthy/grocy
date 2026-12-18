from conftest import default_ids, make_product

PAGES = [
    "/stockoverview", "/purchase", "/consume", "/open", "/transfer", "/inventory", "/stockentries", "/stockjournal",
    "/shoppinglist", "/recipes", "/choresoverview", "/batteriesoverview", "/tasks", "/users", "/manageapikeys",
    "/about", "/masterdata/products", "/masterdata/products/new", "/masterdata/chores/new", "/masterdata/locations",
]


def test_pages_render(client):
    make_product(client)
    for page in PAGES:
        r = client.get(page)
        assert r.status_code == 200, (page, r.text[:500])


def test_purchase_via_form(client):
    pid = make_product(client, "Eggs")
    loc, _ = default_ids(client)
    r = client.post("/purchase", data={"product_id": pid, "amount": "6", "location_id": str(loc)}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get(f"/api/stock/products/{pid}").json()["stock_amount"] == 6
    assert "Eggs" in client.get("/stockoverview").text
    client.post(f"/stockoverview/quick/consume/{pid}")
    assert client.get(f"/api/stock/products/{pid}").json()["stock_amount"] == 5


def test_masterdata_form_save(client):
    r = client.post("/masterdata/locations/new", data={"name": "Pantry", "description": "dry"}, follow_redirects=False)
    assert r.status_code == 303
    names = [l["name"] for l in client.get("/api/objects/locations").json()]
    assert "Pantry" in names


def test_logout(client):
    client.get("/logout")
    assert client.get("/stockoverview", follow_redirects=False).status_code == 302
