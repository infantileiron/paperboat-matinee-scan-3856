from fastapi import APIRouter, Depends, HTTPException

from src.accounts import get_account
from src.audit import record
from src.contracts import Login
from src.security import identity, issue_token, password_matches, require_role
from src.storage import engine
from src.audit import latest

router = APIRouter(prefix="/api")
DUMMY_HASH = "0" * 32 + "." + "0" * 64


@router.post("/auth/login")
def login(payload: Login):
    email = payload.email.strip().lower()
    with engine.begin() as conn:
        account = get_account(conn, email)
        valid = password_matches(payload.password, account["password_hash"] if account else DUMMY_HASH)
        if not valid or account is None:
            raise HTTPException(401, "Invalid credentials")
        record(conn, email, "login", email)
    return {"token": issue_token(account), "token_type": "bearer", "role": account["role"]}


@router.get("/auth/me")
def me(actor=Depends(identity)):
    return actor


@router.get("/audit")
def audit_trail(actor=Depends(require_role("reviewer"))):
    with engine.connect() as conn:
        return latest(conn)
