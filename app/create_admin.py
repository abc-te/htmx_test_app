import argparse
import getpass

from sqlalchemy import select

from app.database import SessionLocal
from app.models.user import User
from app.services.security import hash_password


def create_admin(login_id: str, display_name: str, password: str) -> User:
    login_id = login_id.strip()
    display_name = display_name.strip()
    if not login_id or not display_name:
        raise ValueError("ログインIDと表示名は必須です。")
    if len(password) < 12:
        raise ValueError("パスワードは12文字以上にしてください。")

    with SessionLocal() as db:
        if db.scalar(select(User).where(User.login_id == login_id)):
            raise ValueError(f"ログインID '{login_id}' は既に存在します。")
        user = User(
            login_id=login_id,
            display_name=display_name,
            password_hash=hash_password(password),
            role="admin",
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user


def main() -> None:
    parser = argparse.ArgumentParser(description="初期管理者を安全に作成します。")
    parser.add_argument("--login-id", default="admin")
    parser.add_argument("--display-name", default="管理者")
    args = parser.parse_args()
    password = getpass.getpass("パスワード（12文字以上）: ")
    confirmation = getpass.getpass("パスワード（確認）: ")
    if password != confirmation:
        raise SystemExit("パスワードが一致しません。")
    try:
        user = create_admin(args.login_id, args.display_name, password)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"管理者を作成しました: {user.login_id}")


if __name__ == "__main__":
    main()
