"""Multi-branch / multi-node synchronization with version conflict detection and sync_jobs ledger."""
import httpx
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session
from database import get_db
from config import SERVER_NODE_ID
from models import SyncChange, SyncJob, Branch, AppSetting
from security import current_user, require_permission
from helpers import to_dict, audit, utcnow, log_change

router = APIRouter(prefix="/api/sync", tags=["sync"])

SYNCABLE = {
    "Product", "ProductBarcode", "ProductPrice", "Category", "Brand", "Unit",
    "Customer", "Supplier", "DocumentTemplate", "Device", "AppSetting",
    "StockBalance", "StockMovement", "Sale", "SaleItem", "SalePayment",
    "SalesReturn", "SalesReturnItem", "PurchaseOrder", "GoodsReceipt",
    "PurchaseInvoice", "Expense", "HeldBill", "Branch", "Warehouse",
}


@router.get("/status")
def sync_status(user=Depends(require_permission("sync.run")), db: Session = Depends(get_db)):
    changes = db.execute(select(func.count(SyncChange.id))).scalar_one()
    conflicts = db.execute(select(func.count(SyncChange.id)).where(SyncChange.conflict.is_(True))).scalar_one()
    jobs = db.execute(select(func.count(SyncJob.id))).scalar_one()
    last = db.execute(select(SyncJob).order_by(SyncJob.created_at.desc())).scalars().first()
    peers = db.execute(select(AppSetting).where(AppSetting.key == "sync_peers")).scalar_one_or_none()
    return {"node_id": SERVER_NODE_ID, "changes": changes, "conflicts": conflicts,
            "jobs": jobs, "last_job": to_dict(last) if last else None,
            "peers": (peers.value if peers else ""),
            "server_time": utcnow().isoformat()}


@router.get("/changes")
def get_changes(since: str = "", branch_id: str | None = None, exclude_node: str = "",
                limit: int = 1000, user=Depends(require_permission("sync.run")),
                db: Session = Depends(get_db)):
    stmt = select(SyncChange)
    if since:
        try:
            dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            stmt = stmt.where(SyncChange.created_at > dt)
        except ValueError:
            raise HTTPException(400, "Invalid 'since' ISO timestamp")
    if branch_id:
        stmt = stmt.where(or_(SyncChange.branch_id == branch_id, SyncChange.branch_id.is_(None)))
    if exclude_node:
        stmt = stmt.where(SyncChange.source_node != exclude_node)
    rows = db.execute(stmt.order_by(SyncChange.created_at).limit(min(limit, 5000))).scalars()
    out = [to_dict(r) for r in rows]
    return {"changes": out, "cursor": out[-1]["created_at"] if out else since,
            "count": len(out)}


@router.post("/push")
def push_changes(body: dict, user=Depends(require_permission("sync.run")), db: Session = Depends(get_db)):
    """Receive changes from another branch server; detect version conflicts, apply safe upserts."""
    from ..database import Base
    changes = body.get("changes") or []
    peer = body.get("source_node") or "PEER"
    applied = 0
    skipped = 0
    conflicts = 0
    details = []
    for ch in changes:
        etype = ch.get("entity_type")
        payload = ch.get("payload") or {}
        eid = ch.get("entity_id") or payload.get("id")
        TABLE_MAP = {
            "Product": "products", "ProductBarcode": "product_barcodes",
            "ProductPrice": "product_prices", "Category": "categories", "Brand": "brands",
            "Unit": "units", "Customer": "customers", "Supplier": "suppliers",
            "DocumentTemplate": "document_templates", "Device": "devices",
            "StockBalance": "stock_balances", "StockMovement": "stock_movements",
            "Sale": "sales", "SaleItem": "sale_items", "SalePayment": "sale_payments",
            "SalesReturn": "sales_returns", "SalesReturnItem": "sales_return_items",
            "PurchaseOrder": "purchase_orders", "GoodsReceipt": "goods_receipts",
            "PurchaseInvoice": "purchase_invoices", "Expense": "expenses",
            "HeldBill": "held_bills", "Branch": "branches", "Warehouse": "warehouses",
            "DocumentSequence": "document_sequences", "AppSetting": "app_settings",
        }
        table = Base.metadata.tables.get(TABLE_MAP.get(etype, ""))
        if table is None or not eid:
            skipped += 1
            continue
        try:
            pk = "key" if etype == "AppSetting" else "id"
            existing = db.execute(select(table).where(getattr(table.c, pk) == eid)).first()
            incoming_version = int(payload.get("version") or 1)
            if existing:
                cur = existing._mapping
                cur_version = int(cur.get("version") or 1)
                if cur_version > incoming_version:
                    conflicts += 1
                    db.add(SyncChange(entity_type=etype, entity_id=eid, operation="conflict",
                                      payload=payload, branch_id=ch.get("branch_id"),
                                      source_node=peer, applied=False, conflict=True,
                                      conflict_reason="Local version newer than incoming"))
                    continue
                if cur_version == incoming_version and cur.get("node_id") != peer:
                    conflicts += 1
                    db.add(SyncChange(entity_type=etype, entity_id=eid, operation="conflict",
                                      payload=payload, branch_id=ch.get("branch_id"),
                                      source_node=peer, applied=False, conflict=True,
                                      conflict_reason="Same version from different node"))
                    continue
                values = {k: v for k, v in payload.items() if k in table.c and k != pk}
                db.execute(table.update().where(getattr(table.c, pk) == eid).values(**values))
            else:
                values = {k: v for k, v in payload.items() if k in table.c}
                db.execute(table.insert().values(**values))
            applied += 1
        except Exception as exc:
            conflicts += 1
            details.append(f"{etype}:{eid}: {str(exc)[:120]}")
            db.rollback()
    job = SyncJob(direction="push", peer_node=peer, status="completed" if not conflicts else "completed_with_conflicts",
                  changes_count=applied, conflicts_count=conflicts,
                  details="; ".join(details)[:2000], branch_id=user.branch_id)
    db.add(job)
    audit(db, user, "sync_push", "sync_job", job.id, f"applied={applied} conflicts={conflicts}")
    db.commit()
    return {"applied": applied, "skipped": skipped, "conflicts": conflicts,
            "details": details, "job_id": job.id}


@router.post("/run")
def run_sync(body: dict, user=Depends(require_permission("sync.run")), db: Session = Depends(get_db)):
    """Push local unsent changes to a peer server URL and pull its changes back."""
    peer_url = (body.get("peer_url") or "").strip().rstrip("/")
    if not peer_url.startswith("http"):
        raise HTTPException(400, "Valid peer_url (http://host:8000) required")
    token = body.get("token") or ""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    local_cursor = get_setting(db, f"sync_cursor_{SERVER_NODE_ID}", "")
    sent = []
    try:
        with httpx.Client(timeout=20.0) as client:
            # 1. Push our changes to the peer
            local_changes = db.execute(select(SyncChange).where(SyncChange.source_node == SERVER_NODE_ID)
                                       .order_by(SyncChange.created_at).limit(1000)).scalars()
            payload = [to_dict(c) for c in local_changes if c.operation != "conflict"]
            if payload:
                r = client.post(f"{peer_url}/api/sync/push",
                                json={"source_node": SERVER_NODE_ID, "changes": payload}, headers=headers)
                r.raise_for_status()
                sent = payload
            # 2. Pull peer changes with cursor
            params = {"exclude_node": SERVER_NODE_ID, "limit": 5000}
            if local_cursor:
                params["since"] = local_cursor
            r2 = client.get(f"{peer_url}/api/sync/changes", params=params, headers=headers)
            r2.raise_for_status()
            remote = r2.json()
            remote_changes = remote.get("changes") or []
            if remote_changes:
                from .sync import push_changes
                # apply peer's changes through the same conflict-safe path
                push_changes({"source_node": body.get("peer_node", "PEER"), "changes": remote_changes}, user, db)
            from ..helpers import set_setting
            if remote.get("cursor"):
                set_setting(db, f"sync_cursor_{SERVER_NODE_ID}", remote["cursor"])
            job = SyncJob(direction="bidirectional", peer_node=peer_url, status="completed",
                          changes_count=len(sent) + len(remote_changes), cursor=remote.get("cursor", ""),
                          details=f"pushed={len(sent)} pulled={len(remote_changes)}", branch_id=user.branch_id)
            db.add(job)
            db.commit()
            return {"ok": True, "pushed": len(sent), "pulled": len(remote_changes),
                    "cursor": remote.get("cursor", ""), "job_id": job.id}
    except Exception as exc:
        job = SyncJob(direction="bidirectional", peer_node=peer_url, status="failed",
                      details=str(exc)[:2000], branch_id=user.branch_id)
        db.add(job)
        db.commit()
        raise HTTPException(502, f"Sync failed: {exc}")


@router.get("/jobs")
def list_jobs(limit: int = 100, user=Depends(require_permission("sync.run")), db: Session = Depends(get_db)):
    return [to_dict(x) for x in db.execute(select(SyncJob).order_by(SyncJob.created_at.desc())
                                           .limit(min(limit, 500))).scalars()]


@router.get("/conflicts")
def list_conflicts(limit: int = 100, user=Depends(require_permission("sync.run")), db: Session = Depends(get_db)):
    return [to_dict(x) for x in db.execute(select(SyncChange).where(SyncChange.conflict.is_(True))
                                           .order_by(SyncChange.created_at.desc()).limit(min(limit, 500))).scalars()]


@router.post("/conflicts/{change_id}/resolve")
def resolve_conflict(change_id: str, body: dict, user=Depends(require_permission("sync.run")),
                     db: Session = Depends(get_db)):
    """Resolve by taking 'remote' (re-apply payload) or 'local' (discard incoming)."""
    ch = db.get(SyncChange, change_id)
    if not ch or not ch.conflict:
        raise HTTPException(404, "Conflict not found")
    choice = body.get("choice", "local")
    if choice == "remote":
        return push_changes({"source_node": ch.source_node, "changes": [
            {"entity_type": ch.entity_type, "entity_id": ch.entity_id, "payload": ch.payload,
             "branch_id": ch.branch_id}]}, user, db)
    ch.applied = True
    ch.conflict = False
    ch.conflict_reason = (ch.conflict_reason or "") + " | resolved:local"
    log_change(db, "SyncChange", ch, branch_id=ch.branch_id)
    db.commit()
    return {"ok": True, "resolution": "local"}
