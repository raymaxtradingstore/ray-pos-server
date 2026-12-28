"""Products, barcodes, price levels, customers, suppliers, stock and movements."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, or_, func
from sqlalchemy.orm import Session
from database import get_db
from models import (Product, ProductBarcode, ProductPrice, Category, Brand, Unit,
                      Customer, Supplier, StockBalance, StockMovement, Warehouse,
                      AuditLog, AppSetting)
from security import current_user, require_permission
from helpers import to_dict, audit, log_change, as_float, apply_stock_delta, get_setting

router = APIRouter(prefix="/api", tags=["catalog"])


def _product_dict(db, p):
    d = to_dict(p)
    for table, key, label in [(Category, "category_id", "category_name"),
                              (Brand, "brand_id", "brand_name"),
                              (Unit, "unit_id", "unit_name")]:
        if d.get(key):
            obj = db.get(table, d[key])
            d[label] = obj.name if obj else ""
        else:
            d[label] = ""
    prices = db.execute(select(ProductPrice).where(ProductPrice.product_id == p.id)).scalars()
    d["prices"] = {x.price_level: as_float(x.price) for x in prices}
    return d


@router.get("/products")
def list_products(search: str = "", active_only: bool = False,
                  user=Depends(current_user), db: Session = Depends(get_db)):
    stmt = select(Product)
    if active_only:
        stmt = stmt.where(Product.is_active.is_(True))
    if search:
        s = f"%{search}%"
        stmt = stmt.where(or_(Product.name.ilike(s), Product.sku.ilike(s), Product.barcode.ilike(s)))
    stmt = stmt.order_by(Product.name).limit(1000)
    return [_product_dict(db, p) for p in db.execute(stmt).scalars()]


@router.get("/products/barcode/{code}")
def product_by_barcode(code: str, user=Depends(current_user), db: Session = Depends(get_db)):
    p = db.execute(select(Product).where(Product.is_active.is_(True),
                                         or_(Product.barcode == code, Product.sku == code))).scalar_one_or_none()
    if not p:
        bc = db.execute(select(ProductBarcode).where(ProductBarcode.barcode == code)).scalar_one_or_none()
        if bc:
            p = db.get(Product, bc.product_id)
    if not p:
        raise HTTPException(404, "Product not found")
    return _product_dict(db, p)


@router.get("/products/{product_id}")
def get_product(product_id: str, user=Depends(current_user), db: Session = Depends(get_db)):
    p = db.get(Product, product_id)
    if not p:
        raise HTTPException(404, "Product not found")
    return _product_dict(db, p)


@router.post("/products")
def create_product(body: dict, user=Depends(require_permission("products.edit")), db: Session = Depends(get_db)):
    sku = (body.get("sku") or "").strip()
    if not sku or not (body.get("name") or "").strip():
        raise HTTPException(400, "sku and name required")
    if db.execute(select(Product).where(Product.sku == sku)).scalar_one_or_none():
        raise HTTPException(409, "SKU already exists")
    fields = {k: v for k, v in body.items() if k in Product.__table__.columns and k not in ("id", "created_at", "updated_at")}
    p = Product(**fields)
    db.add(p)
    db.flush()
    _sync_product_extras(db, p, body)
    log_change(db, "Product", p)
    audit(db, user, "product_create", "product", p.id, p.name)
    db.commit()
    return _product_dict(db, p)


@router.put("/products/{product_id}")
def update_product(product_id: str, body: dict, user=Depends(require_permission("products.edit")),
                   db: Session = Depends(get_db)):
    p = db.get(Product, product_id)
    if not p:
        raise HTTPException(404, "Product not found")
    for k, v in body.items():
        if k in Product.__table__.columns and k not in ("id", "created_at"):
            setattr(p, k, v)
    db.flush()
    _sync_product_extras(db, p, body)
    log_change(db, "Product", p)
    audit(db, user, "product_update", "product", p.id, p.name)
    db.commit()
    return _product_dict(db, p)


def _sync_product_extras(db, p, body):
    bc = (body.get("barcode") or "").strip()
    if bc:
        existing = db.execute(select(ProductBarcode).where(ProductBarcode.barcode == bc)).scalar_one_or_none()
        if not existing:
            db.add(ProductBarcode(product_id=p.id, barcode=bc))
            db.flush()
    for extra in body.get("extra_barcodes", []):
        if extra and not db.execute(select(ProductBarcode).where(ProductBarcode.barcode == extra)).scalar_one_or_none():
            db.add(ProductBarcode(product_id=p.id, barcode=extra))
    prices = body.get("prices") or {}
    for level, val in prices.items():
        row = db.execute(select(ProductPrice).where(ProductPrice.product_id == p.id,
                                                    ProductPrice.price_level == level)).scalar_one_or_none()
        if row:
            row.price = val
        else:
            db.add(ProductPrice(product_id=p.id, price_level=level, price=val))
    db.flush()


@router.delete("/products/{product_id}")
def delete_product(product_id: str, user=Depends(require_permission("products.edit")), db: Session = Depends(get_db)):
    p = db.get(Product, product_id)
    if not p:
        raise HTTPException(404, "Product not found")
    referenced = db.execute(select(Product.id).where(Product.id == product_id)).first()
    # Soft delete preserves historical invoice integrity across all branches
    p.is_active = False
    log_change(db, "Product", p, "disable")
    audit(db, user, "product_delete", "product", p.id, p.name)
    db.commit()
    return {"ok": True}


# ---------- Stock ----------
@router.get("/stock")
def list_stock(search: str = "", warehouse_id: str | None = None,
               user=Depends(require_permission("stock.view")), db: Session = Depends(get_db)):
    wh = warehouse_id or (db.execute(select(Warehouse).where(Warehouse.is_active.is_(True))
                                     .order_by(Warehouse.created_at)).scalars().first().id)
    stmt = (select(Product.id, Product.sku, Product.name, Product.reorder_level, Product.cost_price,
                   func.coalesce(StockBalance.quantity, 0).label("quantity"))
            .outerjoin(StockBalance, (StockBalance.product_id == Product.id) & (StockBalance.warehouse_id == wh))
            .where(Product.is_active.is_(True)))
    if search:
        s = f"%{search}%"
        stmt = stmt.where(or_(Product.name.ilike(s), Product.sku.ilike(s), Product.barcode.ilike(s)))
    rows = db.execute(stmt.order_by(Product.name).limit(1000)).all()
    out = []
    for pid, sku, name, reorder, cost, qty in rows:
        q = as_float(qty)
        out.append({"id": pid, "sku": sku, "name": name, "reorder_level": as_float(reorder),
                    "quantity": q, "cost_price": as_float(cost), "stock_value": q * as_float(cost)})
    return out


@router.get("/stock/balance/{product_id}")
def stock_balance(product_id: str, warehouse_id: str | None = None,
                  user=Depends(current_user), db: Session = Depends(get_db)):
    wh = warehouse_id or (db.execute(select(Warehouse).where(Warehouse.is_active.is_(True))
                                     .order_by(Warehouse.created_at)).scalars().first().id)
    bal = db.execute(select(StockBalance).where(StockBalance.product_id == product_id,
                                                StockBalance.warehouse_id == wh)).scalar_one_or_none()
    return {"quantity": as_float(bal.quantity) if bal else 0.0, "warehouse_id": wh}


@router.post("/stock/adjust")
def adjust_stock(body: dict, user=Depends(require_permission("stock.adjust")), db: Session = Depends(get_db)):
    product_id = body.get("product_id")
    wh = body.get("warehouse_id") or (db.execute(select(Warehouse).where(Warehouse.is_active.is_(True))
                                                 .order_by(Warehouse.created_at)).scalars().first().id)
    if not product_id or not db.get(Product, product_id):
        raise HTTPException(400, "Valid product_id required")
    bal = db.execute(select(StockBalance).where(StockBalance.product_id == product_id,
                                                StockBalance.warehouse_id == wh)).scalar_one_or_none()
    current = as_float(bal.quantity) if bal else 0.0
    delta = as_float(body.get("new_quantity")) - current
    allow_neg = get_setting(db, "negative_stock_allowed", "1", user.branch_id) == "1"
    new_q = apply_stock_delta(db, product_id, wh, delta, "adjustment", "adjustment", None,
                              body.get("reason", ""), user.id, allow_negative=allow_neg,
                              branch_id=user.branch_id)
    audit(db, user, "stock_adjust", "product", product_id, f"delta={delta} reason={body.get('reason','')}")
    db.commit()
    return {"quantity": new_q, "delta": delta}


@router.post("/stock/transfer")
def transfer_stock(body: dict, user=Depends(require_permission("stock.adjust")), db: Session = Depends(get_db)):
    """Inter-warehouse / inter-branch stock transfer with full ledger (two atomic deltas)."""
    pid = body.get("product_id")
    src, dst = body.get("from_warehouse_id"), body.get("to_warehouse_id")
    qty = as_float(body.get("quantity"))
    if not pid or not src or not dst or src == dst or qty <= 0:
        raise HTTPException(400, "product_id, two distinct warehouses and positive quantity required")
    note = body.get("note", "")
    apply_stock_delta(db, pid, src, -qty, "transfer_out", "transfer", None, note, user.id,
                      allow_negative=get_setting(db, "negative_stock_allowed", "1", user.branch_id) == "1",
                      branch_id=user.branch_id)
    apply_stock_delta(db, pid, dst, qty, "transfer_in", "transfer", None, note, user.id,
                      allow_negative=True, branch_id=user.branch_id)
    audit(db, user, "stock_transfer", "product", pid, f"{qty} {src} -> {dst}")
    db.commit()
    return {"ok": True}


@router.get("/stock/movements")
def stock_movements(product_id: str | None = None, limit: int = 300,
                    user=Depends(require_permission("stock.view")), db: Session = Depends(get_db)):
    stmt = select(StockMovement, Product.name, Product.sku).join(Product, Product.id == StockMovement.product_id)
    if product_id:
        stmt = stmt.where(StockMovement.product_id == product_id)
    rows = db.execute(stmt.order_by(StockMovement.created_at.desc()).limit(min(limit, 1000))).all()
    out = []
    for mv, name, sku in rows:
        d = to_dict(mv)
        d["product_name"] = name
        d["sku"] = sku
        out.append(d)
    return out


# ---------- Customers / Suppliers ----------
@router.get("/customers")
def list_customers(search: str = "", user=Depends(current_user), db: Session = Depends(get_db)):
    stmt = select(Customer).where(Customer.is_active.is_(True))
    if search:
        s = f"%{search}%"
        stmt = stmt.where(or_(Customer.name.ilike(s), Customer.phone.ilike(s)))
    return [to_dict(x) for x in db.execute(stmt.order_by(Customer.name).limit(500)).scalars()]


@router.post("/customers")
def upsert_customer(body: dict, user=Depends(current_user), db: Session = Depends(get_db)):
    cid = body.get("id")
    c = db.get(Customer, cid) if cid else None
    if c:
        for k, v in body.items():
            if k in Customer.__table__.columns and k not in ("id", "created_at"):
                setattr(c, k, v)
    else:
        c = Customer(**{k: v for k, v in body.items() if k in Customer.__table__.columns})
        db.add(c)
    db.flush()
    log_change(db, "Customer", c)
    audit(db, user, "customer_upsert", "customer", c.id, c.name)
    db.commit()
    return to_dict(c)


@router.delete("/customers/{customer_id}")
def deactivate_customer(customer_id: str, user=Depends(current_user), db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if not c:
        raise HTTPException(404, "Not found")
    c.is_active = False
    log_change(db, "Customer", c)
    db.commit()
    return {"ok": True}


@router.get("/suppliers")
def list_suppliers(search: str = "", user=Depends(current_user), db: Session = Depends(get_db)):
    stmt = select(Supplier).where(Supplier.is_active.is_(True))
    if search:
        s = f"%{search}%"
        stmt = stmt.where(or_(Supplier.name.ilike(s), Supplier.phone.ilike(s)))
    return [to_dict(x) for x in db.execute(stmt.order_by(Supplier.name).limit(500)).scalars()]


@router.post("/suppliers")
def upsert_supplier(body: dict, user=Depends(current_user), db: Session = Depends(get_db)):
    sid = body.get("id")
    s = db.get(Supplier, sid) if sid else None
    if s:
        for k, v in body.items():
            if k in Supplier.__table__.columns and k not in ("id", "created_at"):
                setattr(s, k, v)
    else:
        s = Supplier(**{k: v for k, v in body.items() if k in Supplier.__table__.columns})
        db.add(s)
    db.flush()
    log_change(db, "Supplier", s)
    audit(db, user, "supplier_upsert", "supplier", s.id, s.name)
    db.commit()
    return to_dict(s)


@router.delete("/suppliers/{supplier_id}")
def deactivate_supplier(supplier_id: str, user=Depends(current_user), db: Session = Depends(get_db)):
    s = db.get(Supplier, supplier_id)
    if not s:
        raise HTTPException(404, "Not found")
    s.is_active = False
    log_change(db, "Supplier", s)
    db.commit()
    return {"ok": True}


@router.get("/audit-logs")
def audit_logs(limit: int = 300, user=Depends(require_permission("settings.view")), db: Session = Depends(get_db)):
    return [to_dict(x) for x in db.execute(select(AuditLog).order_by(AuditLog.created_at.desc())
                                           .limit(min(limit, 1000))).scalars()]

