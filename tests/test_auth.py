from conftest import login


def test_login_success(client):
    response = client.post("/login", data={"login_id": "admin", "password": "password"})
    assert response.status_code == 200
    assert client.cookies.get("session_id")


def test_login_wrong_password(client):
    response = client.post("/login", data={"login_id": "admin", "password": "bad"})
    assert response.status_code == 400


def test_logout(client):
    headers, _ = login(client)
    response = client.post("/logout", headers=headers)
    assert response.status_code == 200
    assert client.cookies.get("session_id") is None


def test_unauthenticated_tables_redirects(client):
    response = client.get("/tables", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_disabled_user_cannot_login(client):
    response = client.post("/login", data={"login_id": "disabled", "password": "password"})
    assert response.status_code == 400
