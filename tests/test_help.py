from conftest import login


def test_help_page_is_available_to_admin_and_readonly_users(client):
    login(client)
    response = client.get("/help")
    assert response.status_code == 200
    assert "Metadata Adminの使い方" in response.text
    assert "計算列を設定する" in response.text
    assert "別テーブルを参照する" in response.text
    assert "変更案を作成・レビューする" in response.text
    assert "変更案はDBへ自動適用されません" in response.text
    assert "列単位の無効化操作はありません" in response.text
    assert "その他の操作" in response.text
    assert "実データ画面では行の削除・無効化は行いません" in response.text
    assert "登録操作は取り消せません" in response.text
    assert "却下後は" in response.text

    client.post("/logout", headers={"X-CSRF-Token": "invalid"})
    client.cookies.clear()
    login(client, "viewer")
    response = client.get("/help")
    assert response.status_code == 200
    assert "制限ユーザー：許可されたテーブル・列を利用可能" in response.text
    assert "変更履歴・取消・権限管理" in response.text


def test_help_page_requires_login(client):
    response = client.get("/help", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
