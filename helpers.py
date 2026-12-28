import json
from datetime import datetime, timezone
from fastapi import HTTPException
from sqlalchemy import select, func
from models import (AuditLog, AppSetting, DocumentSequence, SyncChange, Branch, Product,
                     StockBalance, StockMovement)
from config import SERVER_NODE_ID


def utcnow():
    return datetime.now(timezone.utc)


def as_float(v):
    return float(v or 0)


def to_dict(obj):
    """Serialize a SQLAlchemy object to JSON-safe dict (Decimal -> float, datetime -> iso)."""
    out = {}
    for c in obj.__table__.columns:
        v = getattr(obj, c.name)
        if isinstance(v, datetime):
            v = v.isoformat()
        elif hasattr(v, "as_tuple"):  # Decimal
            v = float(v)
        out[c.name] = v
    return out


def audit(db, user, action, entity="", entity_id="", details=""):
    row = AuditLog(user_id=getattr(user, "id", None),
                   username=getattr(user, "username", ""),
                   action=action, entity=entity, entity_id=str(entity_id or ""),
                   details=str(details or ""))
    db.add(row)


def log_change(db, entity_type, obj, operation="upsert", branch_id=None, source_node=None):
    """Record a change in the replication log (created_at is the sync cursor)."""
    ts = utcnow()
    obj.updated_at = ts
    db.add(SyncChange(
        entity_type=entity_type, entity_id=str(obj.id), operation=operation,
        payload=to_dict(obj), branch_id=branch_id or getattr(obj, "branch_id", None),
        source_node=source_node or SERVER_NODE_ID, created_at=ts, updated_at=ts,
    ))


def get_setting(db, key, default="", branch_id=None):
    stmt = select(AppSetting).where(AppSetting.key == key)
    if branch_id is not None:
        stmt = stmt.where((AppSetting.branch_id == branch_id) | (AppSetting.branch_id.is_(None)))
        stmt = stmt.order_by(AppSetting.branch_id.desc().nullslast())
    else:
        stmt = stmt.where(AppSetting.branch_id.is_(None))
    row = db.execute(stmt).first()
    return row[0].value if row else default


def set_setting(db, key, value, branch_id=None):
    stmt = select(AppSetting).where(AppSetting.key == key)
    stmt = stmt.where(AppSetting.branch_id == branch_id if branch_id else AppSetting.branch_id.is_(None))
    row = db.execute(stmt).scalar_one_or_none()
    if row:
        row.value = str(value)
    else:
        db.add(AppSetting(key=key, value=str(value), branch_id=branch_id))
    db.flush()


def next_doc_no(db, branch_id, doc_type, prefix=None, lock=True):
    """Concurrency-safe invoice/document number allocation using row lock on the sequence."""
    stmt = select(DocumentSequence).where(DocumentSequence.branch_id == branch_id,
                                          DocumentSequence.doc_type == doc_type)
    if lock:
        stmt = stmt.with_for_update()
    seq = db.execute(stmt).scalar_one_or_none()
    if not seq:
        # insert with conflict handling for first concurrent caller
        seq = DocumentSequence(branch_id=branch_id, doc_type=doc_type,
                               prefix=prefix or doc_type.upper(), next_no=1)
        db.add(seq)
        try:
            db.flush()
        except Exception:
            db.rollback()
            stmt = select(DocumentSequence).where(DocumentSequence.branch_id == branch_id,
                                                  DocumentSequence.doc_type == doc_type).with_for_update()
            seq = db.execute(stmt).scalar_one()
    if prefix:
        seq.prefix = prefix
    number = f"{seq.prefix}-{seq.next_no:06d}"
    seq.next_no += 1
    db.flush()
    return number


def get_branch(db, branch_id=None):
    if branch_id:
        b = db.get(Branch, branch_id)
        if not b:
            raise HTTPException(404, "Branch not found")
        return b
    b = db.execute(select(Branch).where(Branch.is_active.is_(True)).order_by(Branch.created_at)).scalars().first()
    if not b:
        raise HTTPException(400, "No active branch configured")
    return b


def apply_stock_delta(db, product_id, warehouse_id, delta, movement_type,
                      ref_type=None, ref_id=None, note="", user_id=None, allow_negative=True,
                      node_id=None, branch_id=None):
    """Update stock_balances cache and append immutable stock_movements ledger."""
    stmt = select(StockBalance).where(StockBalance.product_id == product_id,
                                      StockBalance.warehouse_id == warehouse_id)
    if db.bind.dialect.name != "sqlite":
        stmt = stmt.with_for_update()
    bal = db.execute(stmt).scalar_one_or_none()
    if not bal:
        bal = StockBalance(product_id=product_id, warehouse_id=warehouse_id, quantity=0,
                           branch_id=branch_id, node_id=node_id or SERVER_NODE_ID)
        db.add(bal)
        db.flush()
    new_q = as_float(bal.quantity) + as_float(delta)
    if not allow_negative and new_q < -0.0001:
        raise HTTPException(400, f"Insufficient stock. Available {as_float(bal.quantity)}, required {-as_float(delta)}")
    bal.quantity = new_q
    bal.updated_at = utcnow()
    mv = StockMovement(product_id=product_id, warehouse_id=warehouse_id,
                       movement_type=movement_type, quantity=float(delta),
                       ref_type=ref_type, ref_id=ref_id, note=note, user_id=user_id,
                       branch_id=branch_id, node_id=node_id or SERVER_NODE_ID)
    db.add(mv)
    db.flush()
    log_change(db, "StockBalance", bal, branch_id=branch_id, source_node=node_id)
    log_change(db, "StockMovement", mv, branch_id=branch_id, source_node=node_id)
    return new_q
