from datetime import datetime, timedelta, timezone
from hashlib import pbkdf2_hmac
from hmac import compare_digest
from secrets import token_hex

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.accounts import get_account
from src.settings import JWT_ISSUER, JWT_SECRET
from src.storage import engine

bearer = HTTPBearer(auto_error=False)
ROLES = ("analyst", "reviewer", "viewer")
ITERATIONS = 260_000


def hash_password(password, salt=None):
    salt = salt or token_hex(16)
    digest = pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), ITERATIONS)
    return f"{salt}.{digest.hex()}"


def password_matches(password, stored):
    return compare_digest(hash_password(password, stored.split(".", 1)[0]), stored)


def issue_token(account):
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": account["email"], "iss": JWT_ISSUER, "iat": now, "exp": now + timedelta(hours=2)},
        JWT_SECRET, algorithm="HS256",
    )


def identity(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    error = HTTPException(401, "Valid bearer token required", headers={"WWW-Authenticate": "Bearer"})
    if credentials is None:
        raise error
    try:
        claims = jwt.decode(
            credentials.credentials, JWT_SECRET, algorithms=["HS256"], issuer=JWT_ISSUER,
            options={"require": ["sub", "iss", "iat", "exp"]},
        )
    except jwt.InvalidTokenError:
        raise error from None
    with engine.connect() as conn:
        account = get_account(conn, claims["sub"])
    if account is None or account["role"] not in ROLES:
        raise error
    return {"email": account["email"], "role": account["role"]}


def require_role(role):
    def authorize(actor=Depends(identity)):
        if actor["role"] != role:
            raise HTTPException(403, f"Role required: {role}")
        return actor
    return authorize
