import bcrypt
import jwt
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from config import JWT_SECRET, JWT_ALGORITHM, ACCESS_TOKEN_EXPIRE_MINUTES
from database import get_db

bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("ascii"))
    except Exception:
        return False


def create_token(user_id: str, username: str, role: str, branch_id: str) -> str:
    payload = {
        "sub": user_id, "username": username, "role": role, "branch_id": branch_id,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token")


def current_user(credentials: HTTPAuthorizationCredentials = Depends(bearer), db: Session = Depends(get_db)):
    from .models import User
    if credentials is None:
        raise HTTPException(status_code=401, detail="Login required")
    data = decode_token(credentials.credentials)
    user = db.get(User, data["sub"])
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="Inactive user")
    return user


def require_permission(code: str):
    def checker(user=Depends(current_user), db: Session = Depends(get_db)):
        from .models import RolePermission, Permission
        if user.role_name == "Admin":
            return user
        ok = (db.query(Permission.id)
              .join(RolePermission, RolePermission.permission_id == Permission.id)
              .filter(RolePermission.role_id == user.role_id, Permission.code == code)
              .first())
        if not ok:
            raise HTTPException(status_code=403, detail=f"Permission required: {code}")
        return user
    return checker
