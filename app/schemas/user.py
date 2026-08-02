from dataclasses import dataclass


@dataclass
class UserInput:
    login_id: str
    display_name: str
    role: str
    password: str | None = None
    is_active: bool = True

