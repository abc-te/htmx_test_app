from dataclasses import dataclass


@dataclass
class LoginInput:
    login_id: str
    password: str

