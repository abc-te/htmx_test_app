# ER図・関連テーブル可視化

## 1. このアプリの管理DB

このアプリケーションは、マスタデータそのものではなく、マスタテーブルの定義情報を管理する。

主な永続化テーブルは以下である。

```mermaid
erDiagram
    users ||--o{ sessions : has
    users ||--o{ audit_logs : changes
    users ||--o{ data_permissions : has
    managed_tables ||--o{ data_permissions : limits
    managed_tables ||--o{ managed_columns : has
    managed_tables ||--o{ change_proposals : has
    managed_tables ||--o{ input_rules : has
    managed_columns ||--o{ input_rules : target
    managed_tables ||--o| managed_table_periods : valid_in
    managed_tables ||--o| managed_table_period_protections : protected_by
    audit_logs ||--o| period_corrections : explained_by
    managed_tables ||--o{ trend_views : shown_as
    trend_views ||--o| trend_standard_periods : compared_by
    input_rules ||--o{ input_rule_violations : detects
    input_rules ||--o| input_rule_checks : checked
    managed_columns ||--o{ representative_values : has
    change_proposals ||--o{ migration_applications : applied_as
    change_proposals ||--o{ change_proposal_snapshots : keeps

    users {
        bigint id PK
        string login_id UK
        string display_name
        string password_hash
        string role
        boolean is_active
        datetime created_at
        datetime updated_at
    }

    sessions {
        bigint id PK
        string session_id UK
        string csrf_token
        bigint user_id FK
        datetime created_at
        datetime expires_at
        datetime revoked_at
        datetime last_accessed_at
        string user_agent
        string ip_address
    }

    managed_tables {
        bigint id PK
        string schema_name UK
        string physical_table_name UK
        string logical_table_name
        text description
        text purpose
        string owner_department
        string data_owner
        string source_system
        string update_frequency
        text related_systems
        string status
        text remarks
        boolean is_active
        bigint created_by
        bigint updated_by
        integer version
    }

    managed_columns {
        bigint id PK
        bigint table_id FK
        string physical_column_name UK
        string logical_column_name
        text description
        string data_type
        string column_kind
        text calculation_formula
        integer data_length
        integer numeric_precision
        integer numeric_scale
        boolean is_nullable
        boolean is_primary_key
        boolean is_unique
        boolean is_foreign_key
        string foreign_table_name
        string foreign_column_name
        string default_value
        string input_format
        string unit
        string value_range
        string confidentiality_level
        integer sort_order
        boolean is_active
        bigint created_by
        bigint updated_by
        integer version
    }

    representative_values {
        bigint id PK
        bigint column_id FK
        string value UK
        string label
        text description
        text usage_condition
        text remarks
        integer sort_order
        boolean is_active
        bigint created_by
        bigint updated_by
        integer version
    }

    data_permissions {
        bigint id PK
        bigint user_id FK
        bigint table_id FK
        boolean can_view
        boolean can_edit
        json visible_columns
        json editable_columns
    }

    input_rules {
        bigint id PK
        bigint table_id FK
        bigint target_column_id FK
        string name
        text expression
        string message
        string status
        bigint created_by
        bigint updated_by
        integer version
    }

    input_rule_violations {
        bigint id PK
        bigint rule_id FK
        bigint table_id FK
        json row_key
        string row_key_hash
        text result
        string cause
        datetime detected_at
        datetime last_seen_at
        datetime resolved_at
    }

    input_rule_checks {
        bigint rule_id PK
        datetime checked_at
        integer checked_rows
        integer violation_count
        datetime marked_at
        text note
    }

    trend_views {
        bigint id PK
        bigint table_id FK
        string name
        text description
        string month_column
        json row_columns
        string numerator_column
        string denominator_column
        string standard_reference
        string standard_table
        string standard_key
        string standard_result
        integer digits
        numeric warning_pct
        numeric alert_pct
        boolean is_active
        bigint created_by
        bigint updated_by
        datetime created_at
        datetime updated_at
        integer version
    }

    managed_table_periods {
        bigint table_id PK
        json key_columns
        string from_column
        string to_column
        bigint created_by
        bigint updated_by
        datetime created_at
        datetime updated_at
        integer version
    }

    managed_table_period_protections {
        bigint table_id PK
        bigint created_by
        datetime created_at
    }

    period_corrections {
        bigint audit_log_id PK
        date affected_from
        string reason
    }

    trend_standard_periods {
        bigint view_id PK
        string from_column
        string to_column
    }

    audit_logs {
        bigint id PK
        string entity_type
        bigint entity_id
        string operation
        json before_data
        json after_data
        bigint changed_by FK
        datetime changed_at
        string request_id
    }

    change_proposals {
        bigint id PK
        bigint table_id FK
        string title
        text description
        string status
        json proposal_data
        bigint created_by
        bigint updated_by
        bigint approved_by
        bigint rejected_by
        bigint applied_by
        string applied_revision
        integer version
    }

    change_proposal_snapshots {
        bigint id PK
        bigint proposal_id FK
        string kind
        json data
        datetime created_at
        bigint created_by
    }

    migration_applications {
        bigint id PK
        bigint proposal_id FK
        string revision_id
        string environment
        bigint applied_by
        datetime applied_at
        text notes
    }
```

## 2. 関連の考え方

内部DB上の物理的な外部キーは、主に以下である。

| From | To | 意味 |
| --- | --- | --- |
| `sessions.user_id` | `users.id` | セッションの所有ユーザー |
| `managed_columns.table_id` | `managed_tables.id` | 列が所属するテーブル |
| `representative_values.column_id` | `managed_columns.id` | 値の候補が所属する列 |
| `data_permissions.user_id` / `table_id` | `users.id` / `managed_tables.id` | 実データ権限の対象 |
| `input_rules.table_id` / `target_column_id` | `managed_tables.id` / `managed_columns.id` | 入力ルールの対象 |
| `input_rule_violations.rule_id` / `table_id` | `input_rules.id` / `managed_tables.id` | 違反したルールと表 |
| `input_rule_checks.rule_id` | `input_rules.id` | 全行検査の状況 |
| `managed_table_periods.table_id` | `managed_tables.id` | 適用期間の列 |
| `managed_table_period_protections.table_id` | `managed_tables.id` | 過去の版の保護 |
| `period_corrections.audit_log_id` | `audit_logs.id` | 過去の版を訂正した理由 |
| `trend_views.table_id` | `managed_tables.id` | 推移を見せるテーブル |
| `trend_standard_periods.view_id` | `trend_views.id` | 標準の適用期間の列 |
| `change_proposals.table_id` | `managed_tables.id` | 変更案の対象テーブル |
| `migration_applications.proposal_id` | `change_proposals.id` | 変更案の適用履歴 |
| `change_proposal_snapshots.proposal_id` | `change_proposals.id` | 変更案の比較元と、承認した内容 |

一方で、管理対象マスタ同士の関連は、実DBの外部キーではなく、列定義上の以下の項目から表現する。

| 項目 | 意味 |
| --- | --- |
| `managed_columns.is_foreign_key` | 対象列が外部キー相当か |
| `managed_columns.foreign_table_name` | 参照先の物理テーブル名 |
| `managed_columns.foreign_column_name` | 参照先の物理列名 |

つまり、アプリ内部のER図と、業務マスタ定義としての関連図は別物として扱う。

## 3. 管理対象マスタ関連図の例

開発用ダミーデータを前提にした、業務マスタ同士の関連イメージは以下である。

```mermaid
erDiagram
    m_products }o--|| m_suppliers : supplier_code
    m_products }o--|| m_departments : owner_department_code
    m_processes }o--|| m_products : product_code
    m_equipments }o--|| m_processes : process_code
    m_equipments }o--|| m_departments : department_code
    m_departments }o--o| m_departments : parent_department_code

    m_products {
        bigint id PK
        string code
        string name
        string product_category
        string supplier_code FK
        string owner_department_code FK
        boolean is_active
        integer sort_order
    }

    m_suppliers {
        bigint id PK
        string code
        string name
        string supplier_type
        string country_code
        boolean is_active
        integer sort_order
    }

    m_processes {
        bigint id PK
        string code
        string name
        string product_code FK
        integer standard_lead_time
        boolean is_active
        integer sort_order
    }

    m_equipments {
        bigint id PK
        string code
        string name
        string process_code FK
        string department_code FK
        string equipment_status
        boolean is_active
        integer sort_order
    }

    m_departments {
        bigint id PK
        string code
        string name
        string parent_department_code FK
        integer department_level
        boolean is_active
        integer sort_order
    }
```

## 4. 将来的な画面化方針

関連テーブルの可視化を画面に組み込む場合は、以下の流れで生成する。

1. `managed_columns` から `is_foreign_key = true` の列を取得する
2. `foreign_table_name` と一致する `managed_tables.physical_table_name` を探す
3. 参照元テーブル、参照元列、参照先テーブル、参照先列を関連として扱う
4. Mermaid、SVG、または専用のグラフ描画ライブラリで表示する

最初の実装としては、テーブル詳細画面に「関連テーブル」セクションを追加し、以下を表示するのが現実的である。

- このテーブルが参照しているテーブル
- このテーブルを参照しているテーブル
- 関連している列名
- 参照先列名

## 5. 注意点

- `foreign_table_name` は文字列で管理しているため、参照先テーブル名の変更時に自動追従しない
- スキーマ違いで同名テーブルが存在する場合は、現状の `foreign_table_name` だけでは曖昧になる
- 厳密な関連管理を行う場合は、将来的に `foreign_table_id` や `foreign_column_id` を持たせる設計も検討する
- MermaidはGitHubや一部Markdownビューアでは表示できるが、すべての環境で図として表示されるわけではない
