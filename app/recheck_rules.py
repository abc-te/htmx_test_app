"""有効な入力ルールをすべて検査し、違反一覧を更新する。

アプリを通さずにDBを更新した後などに実行する: python -m app.recheck_rules
"""

from app.services.data_editor_violations import utcnow
from app.services.rule_recheck import recheck_next


def main() -> None:
    started = utcnow()
    count = 0
    while recheck_next(force_before=started) is not None:
        count += 1
    print(f"{count}件の入力ルールを検査しました。")


if __name__ == "__main__":
    main()
