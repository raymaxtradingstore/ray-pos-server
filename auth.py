from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from database import get_db
from models import User, Role, Permission, RolePermission, UserBranchAccess, AuditLog
from security import hash_password, verify_password, create_token, current_user, require_permission
from helpers import audit, to_dict, utcnow

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str
    password: str
    branch_id: str | None = None


class UserIn(BaseModel):
    username: str
    full_name: str
    password: str
    role_id: str
    branch_id: str | None = None
    branch_ids: list[str] = []


@router.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(select(User.id).limit(1))
    return {"status": "ok", "service": "RAY POS API", "time": utcnow().isoformat()}


@router.post("/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.execute(select(User).where(User.username == body.username.strip())).scalar_one_or_none()
    if not user or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Invalid username or password")
    branch_id = body.branch_id or user.branch_id
    token = create_token(user.id, user.username, user.role_name, branch_id)
    audit(db, user, "login", "user", user.id, f"branch={branch_id}")
    db.commit()
    branches = [r[0] for r in db.execute(select(UserBranchAccess.branch_id)
                                         .where(UserBranchAccess.user_id == user.id)).all()]
    if not branches:
        branches = [user.branch_id]
    return {"token": token, "user": to_dict(user), "branch_id": branch_id, "branches": branches}


@router.get("/me")
def me(user=Depends(current_user), db: Session = Depends(get_db)):
    branches = [r[0] for r in db.execute(select(UserBranchAccess.branch_id)
                                         .where(UserBranchAccess.user_id == user.id)).all()]
    return {"user": to_dict(user), "branches": branches or [user.branch_id]}


@router.get("/roles")
def list_roles(user=Depends(current_user), db: Session = Depends(get_db)):
    return [to_dict(r) for r in db.execute(select(Role)).scalars()]


@router.get("/permissions")
def list_permissions(user=Depends(require_permission("users.edit")), db: Session = Depends(get_db)):
    return [to_dict(p) for p in db.execute(select(Permission)).scalars()]


@router.get("/users")
def list_users(user=Depends(require_permission("users.edit")), db: Session = Depends(get_db)):
    return [to_dict(u) for u in db.execute(select(User).order_by(User.created_at)).scalars()]


@router.post("/users")
def create_user(body: UserIn, user=Depends(require_permission("users.edit")), db: Session = Depends(get_db)):
    if db.execute(select(User).where(User.username == body.username.strip())).scalar_one_or_none():
        raise HTTPException(409, "Username already exists")
    role = db.get(Role, body.role_id)
    if not role:
        raise HTTPException(400, "Role not found")
    u = User(username=body.username.strip(), full_name=body.full_name.strip(),
             password_hash=hash_password(body.password), role_id=role.id, role_name=role.name,
             branch_id=body.branch_id or user.branch_id)
    db.add(u); db.flush()
    for bid in (body.branch_ids or [u.branch_id]):
        db.add(UserBranchAccess(user_id=u.id, branch_id=bid))
    audit(db, user, "user_create", "user", u.id, u.username)
    db.commit()
    return to_dict(u)


@router.post("/users/{user_id}/password")
def reset_password(user_id: str, body: dict, user=Depends(require_permission("users.edit")),
                   db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    u.password_hash = hash_password(body["password"])
    audit(db, user, "user_password_reset", "user", u.id, u.username)
    db.commit()
    return {"ok": True}


@router.post("/users/{user_id}/active")
def set_active(user_id: str, body: dict, user=Depends(require_permission("users.edit")),
               db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    u.is_active = bool(body.get("is_active", True))
    audit(db, user, "user_active", "user", u.id, str(u.is_active))
    db.commit()
    return {"ok": True}


@router.get("/audit")
def audit_logs(limit: int = 200, user=Depends(require_permission("settings.view")), db: Session = Depends(get_db)):
    rows = db.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(min(limit, 1000))).scalars()
    return [to_dict(r) for r in rows]
