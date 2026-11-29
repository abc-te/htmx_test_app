# マスタテーブル定義管理アプリケーション

FastAPI + htmx/React + PostgreSQL + SQLAlchemy + Nginx による、社内向けのテーブル仕様・項目定義管理と実データ編集のMVPです。

メタデータ管理に加えて、登録済みの定義を利用したExcel風の実データ編集画面を提供します。

- テーブル情報: スキーマ名、物理テーブル名、論理テーブル名、概要、利用目的、管理部署など
- 列情報: 物理列名、論理列名、データ型、必須、PK/FK、一意制約、値域など
- 値の候補: コード値や選択肢、その意味、利用条件など
- 関連テーブル表示: FK定義から参照先・参照元と列の対応を相互に表示
- 操作性: 列一覧の即時検索・固定ヘッダーと、保存完了トーストを提供
- 実データ編集: 検索、ページング、セル編集、Excelからの複数セル貼り付け、行追加
- 計算列: 列定義に安全な式を登録し、React画面で編集内容に合わせて自動再計算。別の表の今の値と、ある日に有効だった値を参照可能
- 入力ルール: 別テーブルの値を含む計算結果や条件で、保存できる値を制限。参照先の変更で生じた違反は違反一覧に自動で表示
- 月ごとの推移: 実績の合計から月ごとの値を求め、標準（当時または今の値）との差異を表とグラフで表示
- 変更履歴: 変更者、対象テーブル・行、操作日時、項目ごとの変更前後を検索・閲覧
- 実データ権限: ユーザー単位でテーブル閲覧、テーブル編集、閲覧列、編集列を制御
- 変更取消: 後続更新を検知しながら更新・インポート前の値へ安全に復元
- 使い方ガイド: 権限に応じた操作手順、Excel貼り付け、計算列、LOOKUP、FAQを画面内で確認
- データ品質・一括運用: FK候補選択、形式・値域検証、CSVプレビューと全件一括反映

設計思想や要件の整理は [docs/design.md](docs/design.md) を参照してください。ER図と関連テーブル可視化は [docs/er.md](docs/er.md)、計算式による入力制約は [docs/input_rules.md](docs/input_rules.md) にまとめています。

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

メタデータは `/tables`、実データのReact編集画面は `/data-editor` です。実データ編集には、対象の物理テーブル、主キー、および有効な列メタデータが必要です。`admin` は全件操作でき、その他ユーザーの実データ権限は `/admin/permissions` で設定します。

ログイン後は `/help` で使い方ガイドを確認できます。テーブル定義、実データ編集、変更履歴の各ナビゲーションから開けます。

計算列は列定義で「列の種類＝計算列」を選び、`CONCAT([code], " / ", [name])` のように設定します。利用できるのは四則演算、比較、`IF`、`ROUND`、`CONCAT`、`COALESCE`、`ABS`、`MIN`、`MAX`、`AND`、`OR`、`NOT`、`ISBLANK`、`LOOKUP` です。計算結果は物理DBへ保存しない仮想列です。

別テーブル参照は `LOOKUP("m_departments", "code", [department_code], "name")` の形式です。参照先は管理対象として登録されたテーブル・通常列に限定され、一覧1ページ分を行ごとではなく一括取得します。データ更新はSSEで、そのテーブルや参照先を開いている編集画面へ通知され、表示位置を保って自動的に更新されます。複数プロセスで動かす場合は `WEB_CONCURRENCY` を設定します。

## 初期ユーザー

`SEED_ADMIN=true` の場合、存在しなければ開発用ユーザーを作成します。パスワードは
`SEED_ADMIN_PASSWORD` と `SEED_VIEWER_PASSWORD` で変更できます。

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

## 本番設定

`.env.example` を参考に環境変数を設定してください。本番では最低限、次の設定が必要です。

```dotenv
APP_ENV=production
SECRET_KEY=<32文字以上の推測困難な値>
COOKIE_SECURE=true
AUTO_CREATE_TABLES=false
SEED_ADMIN=false
DATABASE_URL=<本番用PostgreSQL接続URL>
```

`SECRET_KEY` は、例えば `openssl rand -hex 32` で生成できます。`APP_ENV=production` の場合、
既定の秘密鍵、開発ユーザーの自動作成、起動時のテーブル自動作成、安全でないCookie設定が残っているとアプリは起動しません。

Alembic適用後、初期管理者は対話形式で作成できます。パスワードはコマンド引数や履歴へ残りません。

```bash
docker compose exec app python -m app.create_admin \
  --login-id admin \
  --display-name 管理者
```

## テストデータ作成

Docker Composeの `SEED_ADMIN=true` が有効な場合、アプリ起動時に開発用ユーザー、テーブル定義、部署・製品などのデモデータを自動作成します。

入力ルール、違反、影響の確認などを試せる、原単位と、計算式の制約が多い例のサンプルを作成できます。内容と試し方は [samples/README.md](samples/README.md) を参照してください。

```bash
docker compose exec app python -m app.sample_data
```

React実データ編集画面の性能確認用に、大量の行・列を持つ `public.ui_stress_test` を作成できます。事前にDocker Composeを起動してから実行してください。

```bash
docker compose exec app python -m app.stress_data
```

デフォルトでは `200,000行 × 200列` を作成します。行数と列数を指定する場合は、`--rows` と `--columns` を使用します。

```bash
docker compose exec app python -m app.stress_data \
  --rows 1000 \
  --columns 30
```

既にテストテーブルが存在する場合は処理を中止します。既存のテストテーブルと対応メタデータを削除して作り直す場合は、`--replace` を指定します。

```bash
docker compose exec app python -m app.stress_data \
  --rows 200000 \
  --columns 200 \
  --replace
```

テストテーブルと対応メタデータを削除する場合：

```bash
docker compose exec app python -m app.stress_data --drop
```

利用可能なオプションは次のコマンドでも確認できます。

```bash
docker compose exec app python -m app.stress_data --help
```

> `--replace` と `--drop` は `public.ui_stress_test` とそのメタデータを削除します。業務テーブルには使用しません。

`pytest` が使用するデータはテストごとのSQLiteデータベースに作成され、PostgreSQLの実データには保存されません。

## 入力ルールの再検査

参照先の変更による違反は自動で検出し、全行の検査も24時間ごとに行います（`RULE_RECHECK_HOURS` で変更、0で停止）。アプリを通さずにDBを更新した後は、次のコマンドですぐに検査できます。

```bash
docker compose exec app python -m app.recheck_rules
```

## テスト

```bash
bash scripts/test.sh            # バックエンドとフロントエンド（Docker経由）
bash scripts/test.sh backend    # pytestのみ
```

Python 3.11以上の環境がある場合は `python -m pytest` でも実行できます。

テストはSQLiteを使い、認証、権限、テーブル情報、列情報、値の候補、CSV、楽観ロックを確認します。

## 主要ルーティング

- `GET /login`, `POST /login`, `POST /logout`
- `GET /tables`, `GET /tables/new`, `POST /tables`
- `GET /tables/{table_id}`, `GET /tables/{table_id}/edit`, `PUT /tables/{table_id}`, `DELETE /tables/{table_id}`
- `GET /tables/{table_id}/columns`, `GET /tables/{table_id}/columns/new`, `POST /tables/{table_id}/columns`
- `GET /tables/{table_id}/columns/{column_id}/edit`, `PUT /tables/{table_id}/columns/{column_id}`
- `GET /columns/{column_id}/representative-values`
- `GET /columns/{column_id}/representative-values/new`, `POST /columns/{column_id}/representative-values`
- `GET /columns/{column_id}/representative-values/{value_id}/edit`
- `PUT /columns/{column_id}/representative-values/{value_id}`, `DELETE /columns/{column_id}/representative-values/{value_id}`
- `GET /tables/export`, `POST /tables/import`
- `GET /tables/{table_id}/columns/export`, `POST /tables/{table_id}/columns/import`
- `GET /admin/users`, `POST /admin/users`, `PUT /admin/users/{user_id}`, `POST /admin/users/{user_id}/disable`, `POST /admin/users/{user_id}/enable`
- `GET /admin/permissions`, `POST /admin/permissions/{user_id}`
- `GET /data-editor?table={table_id}`
- `GET /violations`, `POST /violations/recheck/{rule_id}`
- `GET /trends`, `GET /trends/{view_id}/export`, `GET /trends/new`, `GET /trends/{view_id}/edit`, `POST /trends`, `POST /trends/{view_id}`, `POST /trends/{view_id}/active`

## ライセンス

このプロジェクトは[MIT License](LICENSE)の下で公開されています。
