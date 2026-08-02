# 社内向けマスタテーブル定義管理アプリケーション

FastAPI + htmx + PostgreSQL + SQLAlchemy + Nginx による、社内向けのテーブル仕様・項目定義管理MVPです。

このアプリはマスタデータそのものを編集しません。管理対象は、マスタテーブルのメタデータです。

- テーブル情報: スキーマ名、物理テーブル名、論理テーブル名、概要、利用目的、管理部署など
- 列情報: 物理列名、論理列名、データ型、必須、PK/FK、一意制約、値域など
- 代表値情報: コード値やサンプル値、その意味、利用条件など

設計思想や要件の整理は [docs/design.md](docs/design.md) を参照してください。ER図と関連テーブル可視化は [docs/er.md](docs/er.md) にまとめています。

## 起動

プロキシ環境では `.env` にプロキシ情報を設定します。

```dotenv
PROXY_USER_ID=your-user-id
PROXY_PASSWORD=your-password
HTTP_PROXY=http://your-user-id:your-password@proxy.example.local:8080
HTTPS_PROXY=http://your-user-id:your-password@proxy.example.local:8080
NO_PROXY=localhost,127.0.0.1,postgres,app,nginx
```

`docker compose` は自動で `.env` を読み込み、ビルド時とコンテナ実行時の `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` に反映します。ユーザーIDやパスワードに `@`、`:`、`/`、`?`、`#`、`&`、`=` などが含まれる場合はURLエンコードしてください。

```bash
docker compose up --build
```

ブラウザで `http://localhost:8081` を開きます。

## 初期ユーザー

`SEED_ADMIN=true` の場合、存在しなければ以下を作成します。

```text
login_id: admin
password: admin
role: admin
```

```text
login_id: viewer
password: viewer
role: readonly
```

パスワードはPBKDF2でハッシュ化して保存します。Cookieには `session_id` のみを保存し、セッション本体とCSRFトークンはPostgreSQLの `sessions` テーブルで管理します。

## マイグレーション

```bash
python -m alembic upgrade head
```

Docker Composeでは `AUTO_CREATE_TABLES=true` によりMVP確認用に起動時テーブル作成も有効にしています。本番運用では `AUTO_CREATE_TABLES=false` にしてAlembicを使ってください。

## テスト

```bash
python -m pytest
```

テストはSQLiteを使い、認証、権限、テーブル情報、列情報、代表値情報、CSV、楽観ロックを確認します。

## 主要ルーティング

- `GET /login`, `POST /login`, `POST /logout`
- `GET /tables`, `GET /tables/new`, `POST /tables`
- `GET /tables/{table_id}`, `GET /tables/{table_id}/edit`, `PUT /tables/{table_id}`, `DELETE /tables/{table_id}`
- `GET /tables/{table_id}/columns`, `GET /tables/{table_id}/columns/new`, `POST /tables/{table_id}/columns`
- `GET /tables/{table_id}/columns/{column_id}/edit`, `PUT /tables/{table_id}/columns/{column_id}`, `DELETE /tables/{table_id}/columns/{column_id}`
- `GET /columns/{column_id}/representative-values`
- `GET /columns/{column_id}/representative-values/new`, `POST /columns/{column_id}/representative-values`
- `GET /columns/{column_id}/representative-values/{value_id}/edit`
- `PUT /columns/{column_id}/representative-values/{value_id}`, `DELETE /columns/{column_id}/representative-values/{value_id}`
- `GET /tables/export`, `POST /tables/import`
- `GET /tables/{table_id}/columns/export`, `POST /tables/{table_id}/columns/import`
- `GET /admin/users`, `POST /admin/users`, `PUT /admin/users/{user_id}`, `POST /admin/users/{user_id}/disable`
