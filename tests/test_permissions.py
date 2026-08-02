from conftest import login


def test_viewer_permissions(client):
    headers, _ = login(client, "viewer")
    assert client.get("/tables").status_code == 200
    assert client.post(
        "/tables",
        headers=headers,
        data={"schema_name": "public", "physical_table_name": "x", "logical_table_name": "X", "status": "draft"},
    ).status_code == 403
    assert client.post(
        "/tables/import",
        headers=headers,
        files={"file": ("tables.csv", "schema_name,physical_table_name,logical_table_name\npublic,x,X\n", "text/csv")},
    ).status_code == 403
