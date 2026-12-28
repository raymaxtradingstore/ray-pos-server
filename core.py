"""Bootstrap, settings, branches, master data, devices and printer/layout templates."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, func, String
from sqlalchemy.orm import Session
from database import get_db
from models import (Company, Branch, Warehouse, Category, Brand, Unit, ExpenseCategory,
                      BankAccount, AppSetting, DocumentTemplate, Device, PrintJob, Sale,
                      Product, StockBalance, DocumentSequence, SyncJob)
from security import current_user, require_permission
from helpers import to_dict, audit, get_setting, set_setting, log_change, as_float

router = APIRouter(prefix="/api", tags=["core"])

MASTER_MODELS = {
    "categories": Category, "brands": Brand, "units": Unit,
    "expense_categories": ExpenseCategory, "bank_accounts": BankAccount,
}


@router.get("/bootstrap")
def bootstrap(user=Depends(current_user), db: Session = Depends(get_db)):
    """Single call returning everything a client needs at startup."""
    settings = {r.key: r.value for r in db.execute(select(AppSetting)).scalars()
                if r.branch_id is None or r.branch_id == user.branch_id}
    return {
        "company": to_dict(db.execute(select(Company)).scalars().first()),
        "branches": [to_dict(b) for b in db.execute(select(Branch).where(Branch.is_active.is_(True))).scalars()],
        "warehouses": [to_dict(w) for w in db.execute(select(Warehouse).where(Warehouse.is_active.is_(True))).scalars()],
        "settings": settings,
        "templates": [to_dict(t) for t in db.execute(select(DocumentTemplate)).scalars()],
        "devices": [to_dict(d) for d in db.execute(select(Device)).scalars()],
        "masters": {k: [to_dict(x) for x in db.execute(select(m)).scalars()]
                    for k, m in MASTER_MODELS.items()},
        "sequences": [to_dict(s) for s in db.execute(select(DocumentSequence)).scalars()],
    }


@router.get("/settings")
def get_settings(user=Depends(current_user), db: Session = Depends(get_db)):
    return {r.key: r.value for r in db.execute(select(AppSetting)).scalars()
            if r.branch_id is None or r.branch_id == user.branch_id}


@router.put("/settings")
def put_settings(body: dict, user=Depends(require_permission("settings.edit")), db: Session = Depends(get_db)):
    for k, v in body.items():
        set_setting(db, k, v)
    audit(db, user, "settings_update", "settings", "", ",".join(body.keys()))
    db.commit()
    return {"ok": True, "settings": get_settings(user, db)}


@router.get("/branches")
def list_branches(user=Depends(current_user), db: Session = Depends(get_db)):
    return [to_dict(b) for b in db.execute(select(Branch)).scalars()]


@router.post("/branches")
def create_branch(body: dict, user=Depends(require_permission("settings.edit")), db: Session = Depends(get_db)):
    if not body.get("code") or not body.get("name"):
        raise HTTPException(400, "code and name required")
    existing = db.execute(select(Branch).where(Branch.code == body["code"])).scalar_one_or_none()
    if existing:
        raise HTTPException(409, "Branch code exists")
    b = Branch(code=body["code"], name=body["name"], address=body.get("address", ""),
               phone=body.get("phone", ""))
    db.add(b); db.flush()
    for dt, prefix in [("INV", body["code"] + "-INV"), ("SRN", body["code"] + "-SRN"),
                       ("PO", body["code"] + "-PO"), ("GRN", body["code"] + "-GRN"),
                       ("PI", body["code"] + "-PI"), ("PRN", body["code"] + "-PRN"),
                       ("HOLD", body["code"] + "-HOLD")]:
        db.add(DocumentSequence(branch_id=b.id, doc_type=dt, prefix=prefix, next_no=1))
    db.add(Warehouse(branch_id=b.id, code=body["code"] + "-WH", name=body["name"] + " Main Warehouse"))
    audit(db, user, "branch_create", "branch", b.id, b.code)
    log_change(db, "Branch", b)
    db.commit()
    return to_dict(b)


@router.get("/warehouses")
def list_warehouses(user=Depends(current_user), db: Session = Depends(get_db)):
    return [to_dict(w) for w in db.execute(select(Warehouse)).scalars()]


@router.get("/masters/{kind}")
def list_masters(kind: str, user=Depends(current_user), db: Session = Depends(get_db)):
    model = MASTER_MODELS.get(kind)
    if not model: raise HTTPException(404, "Unknown master list")
    return [to_dict(x) for x in db.execute(select(model).order_by(model.name)).scalars()]


@router.post("/masters/{kind}")
def add_master(kind: str, body: dict, user=Depends(require_permission("settings.edit")),
               db: Session = Depends(get_db)):
    model = MASTER_MODELS.get(kind)
    if not model: raise HTTPException(404, "Unknown master list")
    name = (body.get("name") or "").strip()
    if not name: raise HTTPException(400, "name required")
    if db.execute(select(model).where(model.name == name)).scalar_one_or_none():
        raise HTTPException(409, "Already exists")
    obj = model(name=name, **{k: v for k, v in body.items()
                              if k != "name" and k in model.__table__.columns})
    db.add(obj); db.flush()
    log_change(db, kind, obj)
    audit(db, user, "master_add", kind, obj.id, name)
    db.commit()
    return to_dict(obj)


# ---------- Workstation devices / printers ----------
@router.get("/devices")
def list_devices(user=Depends(current_user), db: Session = Depends(get_db)):
    return [to_dict(d) for d in db.execute(select(Device)).scalars()]


@router.put("/devices/{device_id}")
def update_device(device_id: str, body: dict, user=Depends(current_user), db: Session = Depends(get_db)):
    d = db.get(Device, device_id)
    if not d: raise HTTPException(404, "Device not found")
    for k, v in body.items():
        if k in Device.__table__.columns and k not in ("id", "created_at"):
            setattr(d, k, v)
    log_change(db, "Device", d)
    audit(db, user, "device_update", "device", d.id, d.name)
    db.commit()
    return to_dict(d)


@router.post("/devices")
def create_device(body: dict, user=Depends(current_user), db: Session = Depends(get_db)):
    if not body.get("name"): raise HTTPException(400, "name required")
    d = Device(**{k: v for k, v in body.items() if k in Device.__table__.columns})
    db.add(d); db.flush()
    log_change(db, "Device", d)
    audit(db, user, "device_create", "device", d.id, d.name)
    db.commit()
    return to_dict(d)


# ---------- Printer & Layout templates ----------
@router.get("/templates")
def list_templates(user=Depends(current_user), db: Session = Depends(get_db)):
    return [to_dict(t) for t in db.execute(select(DocumentTemplate)).scalars()]


@router.put("/templates/{template_id}")
def update_template(template_id: str, body: dict, user=Depends(require_permission("settings.edit")),
                    db: Session = Depends(get_db)):
    t = db.get(DocumentTemplate, template_id)
    if not t: raise HTTPException(404, "Template not found")
    for k, v in body.items():
        if k in DocumentTemplate.__table__.columns and k not in ("id", "created_at"):
            setattr(t, k, v)
    log_change(db, "DocumentTemplate", t)
    audit(db, user, "template_update", "document_template", t.id, t.name)
    db.commit()
    return to_dict(t)


@router.post("/templates")
def create_template(body: dict, user=Depends(require_permission("settings.edit")),
                    db: Session = Depends(get_db)):
    if not body.get("name") or not body.get("doc_type"):
        raise HTTPException(400, "name and doc_type required")
    t = DocumentTemplate(**{k: v for k, v in body.items() if k in DocumentTemplate.__table__.columns})
    db.add(t); db.flush()
    log_change(db, "DocumentTemplate", t)
    audit(db, user, "template_create", "document_template", t.id, t.name)
    db.commit()
    return to_dict(t)


@router.get("/print-jobs")
def print_jobs(limit: int = 200, user=Depends(require_permission("settings.view")), db: Session = Depends(get_db)):
    return [to_dict(j) for j in db.execute(select(PrintJob).order_by(PrintJob.created_at.desc())
                                           .limit(min(limit, 1000))).scalars()]


@router.post("/print-jobs")
def record_print_job(body: dict, user=Depends(current_user), db: Session = Depends(get_db)):
    j = PrintJob(**{k: v for k, v in body.items() if k in PrintJob.__table__.columns},
                 user_id=user.id, branch_id=user.branch_id)
    db.add(j); db.commit()
    return to_dict(j)


# ---------- Dashboard ----------
@router.get("/dashboard")
def dashboard(user=Depends(current_user), db: Session = Depends(get_db)):
    from ..helpers import utcnow
    today = utcnow().strftime("%Y-%m-%d")
    total, cnt = db.execute(select(func.coalesce(func.sum(Sale.total), 0), func.count(Sale.id))
                            .where(Sale.status == "posted", func.substr(Sale.created_at.cast(String), 1, 10) == today,
                                   Sale.branch_id == user.branch_id)).one()
    low = db.execute(select(func.count(Product.id))
                     .where(Product.is_active.is_(True), Product.branch_id == user.branch_id)).scalar_one()
    neg = db.execute(select(func.count(StockBalance.id))
                     .where(StockBalance.quantity < 0, StockBalance.branch_id == user.branch_id)).scalar_one()
    sync = db.execute(select(func.count(SyncJob.id))).scalar_one()
    return {"today_sales": as_float(total), "today_count": cnt, "products": low,
            "negative_stock": neg, "sync_jobs": sync,
            "low_stock": db.execute(select(func.count(Product.id)).where(Product.is_active.is_(True))).scalar_one()}
