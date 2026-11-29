# CLAUDE.md

Excelで管理していたマスタデータを置き換える、社内向けWebアプリ。複数人が同時に操作する前提で作る（docs/design.md 2.6、5.3）。
返答、画面文言、エラーメッセージ、ドキュメントは日本語で書く。コミットメッセージは既存に合わせて英語のConventional Commits（`feat: ...`）。

## コマンド

ホストのPythonは3.8で動作要件（3.11以上）を満たさず、Node.jsも入っていない。テストはDocker経由で実行する。

```bash
bash scripts/test.sh                                   # バックエンド + フロントエンド
bash scripts/test.sh backend                           # pytestのみ
bash scripts/test.sh backend tests/test_csv.py -k csv  # 対象を絞る（引数はpytestへ渡る）
bash scripts/test.sh frontend                          # node --testのみ
docker compose up --build                              # 起動（http://localhost:8081）
```

Windows側のシェルから実行する場合はWSLを経由する。引用符が崩れやすいので、複雑な処理はスクリプトにする。

```powershell
wsl.exe -d Ubuntu --cd /home/hori/docker/docker-codex/htmx_test_app -- bash scripts/test.sh
```

## 構成

- `app/routers` → `app/services` → `app/repositories` → `app/models`。業務ルールと権限検査はserviceに置く
- メタデータ管理画面: Jinja2 + htmx（`app/templates`、`app/static/js/app.js`）
- 実データ編集・変更履歴画面: React（`frontend/src`）。nginxイメージのビルド時にビルドされる
- ヘッダーは全画面共通（`app/templates/_header.html`、`app/static/css/header.css`）。React側には作らない
- 画面に `approved` や `readonly` などの内部の値を出さない。言葉は `_labels.html` と `FieldSpec` にまとめる
- 実データ編集: `data_editor_service.py`（CSV、検証、入力ルールの判定はmixinに分割）。`managed_tables` / `managed_columns` に登録済みの対象だけをSQLAlchemyのリフレクションで操作する
- 入力項目は `FieldSpec` で定義し、フォーム、検証、CSVヘッダーで共用する

- 原単位の管理は設計案のみ（docs/unit_consumption.md。実装済みは `LOOKUPASOF` と適用期間の設定のみ）。月ごとの推移（`trend_service.py`、`trends.js`）は実装済みで、実データから毎回集計する

## 守ること

- ブラウザから渡されたテーブル名、列名、SQLをそのまま実行しない。メタデータと照合する
- 権限検査（テーブル・列）は必ずサーバー側で行う。一覧、検索、CSV、参照先の値のすべてが対象。計算列を返すときは `_calculate_rows` を通す
- 更新系エンドポイントには `Depends(require_csrf)` を付ける
- 実データとメタデータの更新は `audit_logs` に記録し、同じトランザクションでコミットする
- 実データの行削除・無効化は提供しない。画面から `ALTER TABLE` を実行しない（変更案 → Alembic）
- 更新では `version` による楽観ロックを行う。競合時のフォームに最新の `version` を入れて返さない（再保存で上書きできてしまう）
- DBスキーマを変えたらAlembicマイグレーションも追加する。`alembic/versions` の既存ファイルは書き換えない
- 機能を変えたら、テスト、`docs/design.md`、必要なら `app/templates/help.html` も更新する

## 注意点

- 更新通知は `data_change_events.publish(db, ...)` をコミット前に呼ぶ。接続中にスレッドやDB接続を占有する処理を書かない
- DBを使うルートは `def` で書く（`async def` にしない）。フォームは `Depends(form_values)` で受け取る。リクエスト中に `SessionLocal()` や `engine` で2本目の接続を使わない
- `version` 列のないテーブルでは、`_row_version` の文字列を `version` として扱う
- 計算式による入力制約（入力ルール）は最小構成のみ実装済み。実装範囲は docs/input_rules.md の冒頭を見る
- 実データを書き込む処理を増やしたら、ルールの判定（`_enforce_rules`）、過去の版の判定（`enforce_periods`）、違反の記録（`track_violations`）をコミット前に呼ぶ
- 開発環境は `create_all` でテーブルを作るため、既存テーブルへ列を足しても反映されない。列の追加はAlembicの適用を案内する
- 入力ルールの選択肢は条件式から復元する（`rule_builder.py`）。作られる式の形を変えたら、`parse_choice` も合わせる
- 計算式エンジンは `app/services/formula_engine.py` と `frontend/src/formula.js` の二重実装（`LOOKUPASOF` の版の選び方は `period_versions.py` も）。片方だけ変えず、`tests/formula_cases.json` に両者共通の例を足す
- テストはSQLite、本番はPostgreSQL。行ロックや同時更新の挙動はSQLiteのテストでは確認できない
- `m_*` の業務テーブルはAlembicでは作られず、`AUTO_CREATE_TABLES=true` の起動時に作られる
- 静的ファイルのURLにはキャッシュ対策の `?v=` が付く。CSS/JSを変えたら更新する
- `.env` は読まない、コミットしない。設定項目は `.env.example` を見る
- `docker compose down -v` と `app.stress_data` と `app.sample_data` の `--replace/--drop` はデータを消すため、指示なしに実行しない
