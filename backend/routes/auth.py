from fastapi import APIRouter, HTTPException, Request, Depends
from pydantic import BaseModel, EmailStr, field_validator
from utils.database import get_db
from utils.security import (
    get_password_hash,
    verify_password,
    create_access_token,
    get_current_user_payload,
)
from utils.limiter import limiter
from typing import Optional
from datetime import datetime, timezone
from bson import ObjectId
import logging
import re

logger = logging.getLogger(__name__)
router = APIRouter()


# ── Input Models ────────────────────────────────────────────────────────────

class UserCreate(BaseModel):
    email: EmailStr                    # Pydantic validates email format
    password: str
    name: Optional[str] = "Farmer"

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Password cannot be empty")
        if len(v) > 128:
            raise ValueError("Password must be 128 characters or fewer")
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters long")
        if not re.search(r"[A-Za-z]", v):
            raise ValueError("Password must contain at least one letter")
        if not re.search(r"[0-9]", v):
            raise ValueError("Password must contain at least one number")
        return v

    @field_validator("name")
    @classmethod
    def sanitise_name(cls, v: str) -> str:
        v = v.strip()
        if len(v) > 50:
            raise ValueError("Name must be 50 characters or fewer")
        return v or "Farmer"


class UserLogin(BaseModel):
    email: EmailStr
    password: str

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Password cannot be empty")
        if len(v) > 128:
            raise ValueError("Password must be 128 characters or fewer")
        return v


# ── Routes ──────────────────────────────────────────────────────────────────

@router.post("/register")
@limiter.limit("5/minute")           # Max 5 registration attempts per IP per minute
def register(request: Request, user: UserCreate):
    db = get_db()

    # Case-insensitive duplicate check
    if db.users.find_one({"email": user.email.lower()}):
        raise HTTPException(status_code=400, detail="Email already registered")

    hashed_password = get_password_hash(user.password)
    new_user = {
        "email": user.email.lower(),   # normalise to lowercase
        "password": hashed_password,
        "name": user.name,
        "created_at": datetime.now(timezone.utc),
    }
    result = db.users.insert_one(new_user)
    logger.info(f"New user registered: {user.email.lower()}")

    token = create_access_token({"sub": str(result.inserted_id), "email": user.email.lower()})
    return {"message": "Account created successfully", "token": token, "name": user.name}


@router.post("/login")
@limiter.limit("10/minute")          # Max 10 login attempts per IP per minute
def login(request: Request, user: UserLogin):
    db = get_db()
    db_user = db.users.find_one({"email": user.email.lower()})

    # Use constant-time comparison; same error message for both bad email AND bad password
    # (avoids user-enumeration: attacker can't tell which one was wrong)
    if not db_user or not verify_password(user.password, db_user["password"]):
        logger.warning(f"Failed login attempt for email: {user.email.lower()}")
        raise HTTPException(status_code=401, detail="Invalid email or password")

    token = create_access_token({"sub": str(db_user["_id"]), "email": user.email.lower()})
    logger.info(f"User logged in: {user.email.lower()}")
    return {"message": "Login successful", "token": token, "name": db_user.get("name", "Farmer")}


@router.get("/me")
def get_me(payload: dict = Depends(get_current_user_payload)):

    db = get_db()
    try:
        user = db.users.find_one({"_id": ObjectId(payload["sub"])})
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid token payload")

    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    return {"email": user["email"], "name": user.get("name", "Farmer"), "id": str(user["_id"])}


@router.get("/history")
def get_user_history(payload: dict = Depends(get_current_user_payload)):

    db = get_db()
    history = list(
        db.history.find({"user_id": payload["sub"]})
        .sort("timestamp", -1)
        .limit(50)              # Safety cap — prevents unbounded reads
    )

    for item in history:
        item["_id"] = str(item["_id"])

    return {"history": history}

