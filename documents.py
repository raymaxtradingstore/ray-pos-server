"""Atomic POS sales, voids, returns, purchases, cash shifts, reports, held bills and backups."""
import json
import os
import subprocess
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, func, or_, String
from sqlalchemy.orm import Session
from database import get_db
from config import SERVER_NODE_ID
from models import (Sale, SaleItem, SalePayment, SaleTax, SalesReturn, SalesReturnItem,
                      PurchaseOrder, PurchaseOrderItem, GoodsReceipt, GoodsReceiptItem,
                      PurchaseInvoice, PurchaseInvoiceItem, SupplierPayment, PurchaseReturn,
                      PurchaseReturnItem, Customer, User, Product, CashRegister, CashShift,
                      CashTransaction, Expense, BankAccount, BankTransaction, HeldBill,
                      BackupRecord, AppSetting, Warehouse, StockBalance)
from security import current_user, require_permission
from helpers import (to_dict, audit, log_change, as_float, get_setting,
                       next_doc_no, apply_stock_delta, utcnow)

router = APIRouter(prefix="/api", tags=["documents"])


def _get_warehouse(db, warehouse_id=None, user=None):
    if warehouse_id:
        w = db.get(Warehouse, warehouse_id)
        if not w:
            raise HTTPException(400, "Warehouse not found")
        return w
    stmt = select(Warehouse).where(Warehouse.is_active.is_(True))
    if user and user.branch_id:
        stmt = stmt.where(Warehouse.branch_id == user.branch_id)
    w = db.execute(stmt.order_by(Warehouse.created_at)).scalars().first()
    if not w:
        raise HTTPException(400, "No active warehouse")
    return w


def _sale_dict(db, s):
    d = to_dict(s)
    d["items"] = [to_dict(x) for x in db.execute(select(SaleItem).where(SaleItem.sale_id == s.id)).scalars()]
    d["payments"] = [to_dict(x) for x in db.execute(select(SalePayment).where(SalePayment.sale_id == s.id)).scalars()]
    d["taxes"] = [to_dict(x) for x in db.execute(select(SaleTax).where(SaleTax.sale_id == s.id)).scalars()]
    c = db.get(Customer, s.customer_id) if s.customer_id else None
    u = db.get(User, s.user_id) if s.user_id else None
    d["customer_name"] = c.name if c else ""
    d["cashier_name"] = u.full_name if u else ""
    for it in d["items"]:
        p = db.get(Product, it["product_id"])
        it["sku"] = p.sku if p else ""
    return d


# ---------------- POS / SALES ----------------
@router.post("/sales")
def post_sale(body: dict, user=Depends(require_permission("sales.post")), db: Session = Depends(get_db)):
    """Atomic checkout: locked sequence, price calc, stock ledger, payments, audit, sync change."""
    items = body.get("items") or []
    if not items:
        raise HTTPException(400, "Cart is empty")
    wh = _get_warehouse(db, body.get("warehouse_id"), user)
    branch_id = body.get("branch_id") or user.branch_id or wh.branch_id
    allow_neg = get_setting(db, "negative_stock_allowed", "1", branch_id) == "1"

    subtotal = 0.0
    computed = []
    for it in items:
        qty = as_float(it.get("quantity"))
        price = as_float(it.get("unit_price"))
        disc = as_float(it.get("discount"))
        tax_rate = as_float(it.get("tax_rate"))
        if qty <= 0:
            raise HTTPException(400, "Quantity must be positive")
        line_base = max(qty * price - disc, 0)
        tax_amt = line_base * tax_rate / 100.0
        line_total = line_base + tax_amt
        subtotal += qty * price
        computed.append((it, qty, price, disc, tax_rate, tax_amt, line_total))

    bill_discount = as_float(body.get("bill_discount"))
    line_sum = sum(c[6] for c in computed)
    total = max(line_sum - bill_discount, 0)
    discount_total = sum(c[3] for c in computed) + bill_discount
    tax_total = sum(c[5] for c in computed)

    payments = body.get("payments") or []
    paid_total = sum(as_float(p.get("amount")) for p in payments)
    change_total = max(paid_total - total, 0) if any(p.get("method") == "cash" for p in payments) else 0
    if paid_total < total - 0.01:
        raise HTTPException(400, f"Payment short: total {total:.2f}, paid {paid_total:.2f}")

    # Lock sequence row to guarantee unique invoice numbers across concurrent tills
    invoice_no = next_doc_no(db, branch_id, "INV", body.get("invoice_prefix"))
    s = Sale(invoice_no=invoice_no, branch_id=branch_id, warehouse_id=wh.id,
             customer_id=body.get("customer_id"), user_id=user.id, status="posted",
             subtotal=subtotal, discount_total=discount_total, tax_total=tax_total,
             total=total, paid_total=paid_total, change_total=change_total,
             tax_snapshot={"tax_enabled": get_setting(db, "tax_enabled", "0", branch_id) == "1"},
             note=body.get("note", ""))
    db.add(s)
    db.flush()
    for it, qty, price, disc, tax_rate, tax_amt, line_total in computed:
        db.add(SaleItem(sale_id=s.id, product_id=it["product_id"],
                        description=it.get("description", ""), quantity=qty,
                        unit_price=price, discount=disc, tax_rate=tax_rate,
                        tax_amount=tax_amt, line_total=line_total,
                        price_level=it.get("price_level", "retail")))
        apply_stock_delta(db, it["product_id"], wh.id, -qty, "sale", "sale", s.id,
                          f"Sale {invoice_no}", user.id, allow_negative=allow_neg,
                          node_id=SERVER_NODE_ID, branch_id=branch_id)
    for p in payments:
        db.add(SalePayment(sale_id=s.id, method=p.get("method", "cash"),
                           amount=as_float(p.get("amount")), reference=p.get("reference", "")))
    if tax_total > 0:
        db.add(SaleTax(sale_id=s.id, tax_name="Tax", rate=0, amount=tax_total))
    db.flush()
    log_change(db, "Sale", s, branch_id=branch_id)
    for si in db.execute(select(SaleItem).where(SaleItem.sale_id == s.id)).scalars():
        log_change(db, "SaleItem", si, branch_id=branch_id)
    audit(db, user, "sale_post", "sale", s.id, f"{invoice_no} total={total:.2f}")
    db.commit()
    return {"sale_id": s.id, "invoice_no": invoice_no, "total": total, "change": change_total,
            "sale": _sale_dict(db, s)}


@router.get("/sales")
def list_sales(limit: int = 300, search: str = "", user=Depends(require_permission("sales.view")),
               db: Session = Depends(get_db)):
    stmt = select(Sale, Customer.name, User.full_name).outerjoin(Customer, Customer.id == Sale.customer_id)\
        .outerjoin(User, User.id == Sale.user_id)
    if user.role_name != "Admin":
        stmt = stmt.where(Sale.branch_id == user.branch_id)
    if search:
        s = f"%{search}%"
        stmt = stmt.where(or_(Sale.invoice_no.ilike(s), Customer.name.ilike(s)))
    rows = db.execute(stmt.order_by(Sale.created_at.desc()).limit(min(limit, 1000))).all()
    out = []
    for s, cname, uname in rows:
        d = to_dict(s)
        d["customer_name"] = cname or ""
        d["cashier"] = uname or ""
        out.append(d)
    return out


@router.get("/sales/{sale_id}")
def get_sale(sale_id: str, user=Depends(require_permission("sales.view")), db: Session = Depends(get_db)):
    s = db.get(Sale, sale_id)
    if not s:
        raise HTTPException(404, "Sale not found")
    return _sale_dict(db, s)


@router.get("/sales/by-invoice/{invoice_no}")
def get_sale_by_invoice(invoice_no: str, user=Depends(require_permission("sales.view")),
                        db: Session = Depends(get_db)):
    s = db.execute(select(Sale).where(Sale.invoice_no == invoice_no)).scalar_one_or_none()
    if not s:
        raise HTTPException(404, "Invoice not found")
    return _sale_dict(db, s)


@router.post("/sales/{sale_id}/void")
def void_sale(sale_id: str, body: dict, user=Depends(require_permission("sales.void")),
              db: Session = Depends(get_db)):
    s = db.get(Sale, sale_id)
    if not s:
        raise HTTPException(404, "Sale not found")
    if s.status == "voided":
        raise HTTPException(400, "Already voided")
    reason = body.get("reason", "")
    for it in db.execute(select(SaleItem).where(SaleItem.sale_id == s.id)).scalars():
        apply_stock_delta(db, it.product_id, s.warehouse_id, as_float(it.quantity),
                          "sale_void", "sale", s.id, f"Void {s.invoice_no}: {reason}",
                          user.id, allow_negative=True, branch_id=s.branch_id)
    s.status = "voided"
    s.note = (s.note or "") + f" | VOID: {reason}"
    log_change(db, "Sale", s, branch_id=s.branch_id)
    audit(db, user, "sale_void", "sale", s.id, reason)
    db.commit()
    return {"ok": True}


@router.post("/sales/{sale_id}/return")
def post_sales_return(sale_id: str, body: dict, user=Depends(require_permission("sales.return")),
                      db: Session = Depends(get_db)):
    s = db.get(Sale, sale_id)
    if not s:
        raise HTTPException(404, "Original sale not found")
    items = body.get("items") or []
    if not items:
        raise HTTPException(400, "Return items required")
    rno = next_doc_no(db, s.branch_id, "SRN")
    r = SalesReturn(return_no=rno, sale_id=s.id, customer_id=s.customer_id, user_id=user.id,
                    reason=body.get("reason", ""), total=0, status="posted", branch_id=s.branch_id)
    db.add(r)
    db.flush()
    total = 0.0
    for it in items:
        qty = as_float(it.get("quantity"))
        price = as_float(it.get("unit_price"))
        line = qty * price
        total += line
        db.add(SalesReturnItem(return_id=r.id, product_id=it["product_id"], quantity=qty,
                               unit_price=price, line_total=line,
                               condition_note=it.get("condition", ""), branch_id=s.branch_id))
        apply_stock_delta(db, it["product_id"], s.warehouse_id, qty, "sales_return",
                          "sales_return", r.id, f"Return {rno}", user.id,
                          allow_negative=True, branch_id=s.branch_id)
    r.total = total
    db.flush()
    log_change(db, "SalesReturn", r, branch_id=s.branch_id)
    audit(db, user, "sales_return", "sales_return", r.id, f"{rno} total={total:.2f}")
    db.commit()
    return {"return_id": r.id, "return_no": rno, "total": total}


@router.get("/sales-returns")
def list_sales_returns(user=Depends(require_permission("sales.view")), db: Session = Depends(get_db)):
    rows = db.execute(select(SalesReturn).order_by(SalesReturn.created_at.desc()).limit(300)).scalars()
    return [to_dict(r) for r in rows]


# ---------------- PURCHASES ----------------
@router.post("/purchase-orders")
def create_purchase_order(body: dict, user=Depends(require_permission("purchases.edit")),
                          db: Session = Depends(get_db)):
    items = body.get("items") or []
    po_no = next_doc_no(db, user.branch_id, "PO")
    total = sum(as_float(i.get("quantity")) * as_float(i.get("unit_cost")) for i in items)
    po = PurchaseOrder(po_no=po_no, supplier_id=body.get("supplier_id"),
                       status=body.get("status", "draft"), total=total,
                       note=body.get("note", ""), branch_id=user.branch_id)
    db.add(po)
    db.flush()
    for i in items:
        q, c = as_float(i.get("quantity")), as_float(i.get("unit_cost"))
        db.add(PurchaseOrderItem(po_id=po.id, product_id=i["product_id"], quantity=q,
                                 unit_cost=c, line_total=q * c, branch_id=user.branch_id))
    log_change(db, "PurchaseOrder", po, branch_id=user.branch_id)
    audit(db, user, "po_create", "purchase_order", po.id, po_no)
    db.commit()
    return {"po_id": po.id, "po_no": po_no, "total": total}


@router.post("/goods-receipts")
def receive_goods(body: dict, user=Depends(require_permission("purchases.edit")),
                  db: Session = Depends(get_db)):
    items = body.get("items") or []
    if not items:
        raise HTTPException(400, "GRN items required")
    wh = _get_warehouse(db, body.get("warehouse_id"), user)
    branch_id = wh.branch_id or user.branch_id
    grn_no = next_doc_no(db, branch_id, "GRN")
    total = sum(as_float(i.get("quantity")) * as_float(i.get("unit_cost")) for i in items)
    g = GoodsReceipt(grn_no=grn_no, po_id=body.get("po_id"), supplier_id=body.get("supplier_id"),
                     warehouse_id=wh.id, status="posted", total=total,
                     note=body.get("note", ""), branch_id=branch_id)
    db.add(g)
    db.flush()
    for i in items:
        q, c = as_float(i.get("quantity")), as_float(i.get("unit_cost"))
        db.add(GoodsReceiptItem(grn_id=g.id, product_id=i["product_id"], quantity=q,
                                unit_cost=c, line_total=q * c, branch_id=branch_id))
        apply_stock_delta(db, i["product_id"], wh.id, q, "goods_receipt", "goods_receipt",
                          g.id, f"GRN {grn_no}", user.id, allow_negative=True,
                          branch_id=branch_id)
        prod = db.get(Product, i["product_id"])
        if prod and c > 0:
            prod.cost_price = c
    pi_no = next_doc_no(db, branch_id, "PI")
    pi = PurchaseInvoice(pi_no=pi_no, supplier_id=body.get("supplier_id"), grn_id=g.id,
                         total=total, paid_total=0, status="posted", branch_id=branch_id)
    db.add(pi)
    db.flush()
    for i in items:
        q, c = as_float(i.get("quantity")), as_float(i.get("unit_cost"))
        db.add(PurchaseInvoiceItem(pi_id=pi.id, product_id=i["product_id"], quantity=q,
                                   unit_cost=c, line_total=q * c, branch_id=branch_id))
    log_change(db, "GoodsReceipt", g, branch_id=branch_id)
    log_change(db, "PurchaseInvoice", pi, branch_id=branch_id)
    audit(db, user, "grn_post", "goods_receipt", g.id, grn_no)
    db.commit()
    return {"grn_id": g.id, "grn_no": grn_no, "pi_id": pi.id, "pi_no": pi_no, "total": total}


@router.post("/supplier-payments")
def record_supplier_payment(body: dict, user=Depends(require_permission("purchases.edit")),
                            db: Session = Depends(get_db)):
    sp = SupplierPayment(supplier_id=body.get("supplier_id"), pi_id=body.get("pi_id"),
                         amount=as_float(body.get("amount")), method=body.get("method", "cash"),
                         reference=body.get("reference", ""), branch_id=user.branch_id)
    db.add(sp)
    if body.get("pi_id"):
        pi = db.get(PurchaseInvoice, body["pi_id"])
        if pi:
            pi.paid_total = as_float(pi.paid_total) + as_float(body.get("amount"))
    log_change(db, "SupplierPayment", sp, branch_id=user.branch_id)
    audit(db, user, "supplier_payment", "supplier", body.get("supplier_id"), str(body.get("amount")))
    db.commit()
    return to_dict(sp)


@router.post("/purchase-returns")
def create_purchase_return(body: dict, user=Depends(require_permission("purchases.edit")),
                           db: Session = Depends(get_db)):
    items = body.get("items") or []
    pi = db.get(PurchaseInvoice, body.get("pi_id"))
    if not pi:
        raise HTTPException(400, "Valid purchase invoice required")
    rno = next_doc_no(db, pi.branch_id or user.branch_id, "PRN")
    total = sum(as_float(i.get("quantity")) * as_float(i.get("unit_cost")) for i in items)
    r = PurchaseReturn(pr_no=rno, supplier_id=pi.supplier_id, pi_id=pi.id,
                       reason=body.get("reason", ""), total=total, status="posted",
                       branch_id=pi.branch_id)
    db.add(r)
    db.flush()
    for i in items:
        q, c = as_float(i.get("quantity")), as_float(i.get("unit_cost"))
        db.add(PurchaseReturnItem(pr_id=r.id, product_id=i["product_id"], quantity=q,
                                  unit_cost=c, line_total=q * c, branch_id=r.branch_id))
        grn = db.get(GoodsReceipt, pi.grn_id) if pi.grn_id else None
        wh_id = grn.warehouse_id if grn else _get_warehouse(db, None, user).id
        apply_stock_delta(db, i["product_id"], wh_id,
                          -q, "purchase_return", "purchase_return", r.id, rno, user.id,
                          allow_negative=True, branch_id=r.branch_id)
    log_change(db, "PurchaseReturn", r, branch_id=r.branch_id)
    audit(db, user, "purchase_return", "purchase_return", r.id, rno)
    db.commit()
    return {"pr_id": r.id, "pr_no": rno, "total": total}


def _purchase_table(db, model, supplier_model, date_col):
    stmt = select(model, supplier_model.name).outerjoin(supplier_model, supplier_model.id == model.supplier_id)
    rows = db.execute(stmt.order_by(model.created_at.desc()).limit(300)).all()
    out = []
    for obj, sname in rows:
        d = to_dict(obj)
        d["supplier"] = sname or ""
        d["date"] = (getattr(obj, date_col) or obj.created_at).isoformat()
        out.append(d)
    return out


@router.get("/purchases/overview")
def purchases_overview(user=Depends(require_permission("purchases.view")), db: Session = Depends(get_db)):
    from ..models import Supplier
    return {
        "orders": _purchase_table(db, PurchaseOrder, Supplier, "created_at"),
        "grns": _purchase_table(db, GoodsReceipt, Supplier, "created_at"),
        "invoices": _purchase_table(db, PurchaseInvoice, Supplier, "created_at"),
        "payments": _purchase_table(db, SupplierPayment, Supplier, "created_at"),
        "returns": _purchase_table(db, PurchaseReturn, Supplier, "created_at"),
    }


# ---------------- CASH / EXPENSES ----------------
@router.get("/cash/shift")
def get_open_shift(user=Depends(current_user), db: Session = Depends(get_db)):
    sh = db.execute(select(CashShift).where(CashShift.user_id == user.id,
                                            CashShift.status == "open").order_by(CashShift.created_at.desc())).scalars().first()
    return to_dict(sh) if sh else None


@router.post("/cash/shift/open")
def open_shift(body: dict, user=Depends(require_permission("cash.edit")), db: Session = Depends(get_db)):
    sh = db.execute(select(CashShift).where(CashShift.user_id == user.id,
                                            CashShift.status == "open")).scalars().first()
    if sh:
        return to_dict(sh)
    reg = db.execute(select(CashRegister).where(CashRegister.branch_id == user.branch_id)).scalars().first()
    if not reg:
        reg = CashRegister(name="Main Counter", branch_id=user.branch_id)
        db.add(reg)
        db.flush()
    sh = CashShift(register_id=reg.id, user_id=user.id, opening_float=as_float(body.get("opening_float")),
                   status="open", branch_id=user.branch_id)
    db.add(sh)
    log_change(db, "CashShift", sh, branch_id=user.branch_id)
    audit(db, user, "shift_open", "cash_shift", sh.id, str(sh.opening_float))
    db.commit()
    return to_dict(sh)


@router.post("/cash/shift/{shift_id}/close")
def close_shift(shift_id: str, body: dict, user=Depends(require_permission("cash.edit")),
                db: Session = Depends(get_db)):
    sh = db.get(CashShift, shift_id)
    if not sh:
        raise HTTPException(404, "Shift not found")
    cash_sales = db.execute(select(func.coalesce(func.sum(SalePayment.amount), 0))
                            .join(Sale, Sale.id == SalePayment.sale_id)
                            .where(SalePayment.method == "cash", Sale.status == "posted",
                                   Sale.user_id == sh.user_id, Sale.created_at >= sh.opened_at)).scalar_one()
    cash_in = db.execute(select(func.coalesce(func.sum(CashTransaction.amount), 0))
                         .where(CashTransaction.shift_id == sh.id, CashTransaction.type == "cash_in")).scalar_one()
    cash_out = db.execute(select(func.coalesce(func.sum(CashTransaction.amount), 0))
                          .where(CashTransaction.shift_id == sh.id, CashTransaction.type == "cash_out")).scalar_one()
    expected = as_float(sh.opening_float) + as_float(cash_sales) + as_float(cash_in) - as_float(cash_out)
    closing = as_float(body.get("closing_cash"))
    variance = closing - expected
    sh.closing_cash = closing
    sh.expected_cash = expected
    sh.variance = variance
    sh.status = "closed"
    sh.closed_at = utcnow()
    sh.note = body.get("note", "")
    log_change(db, "CashShift", sh, branch_id=sh.branch_id)
    audit(db, user, "shift_close", "cash_shift", sh.id, f"expected={expected} variance={variance}")
    db.commit()
    return {"expected": expected, "variance": variance}


@router.post("/cash/transaction")
def add_cash_tx(body: dict, user=Depends(require_permission("cash.edit")), db: Session = Depends(get_db)):
    tx = CashTransaction(shift_id=body["shift_id"], type=body.get("type", "cash_in"),
                         amount=as_float(body.get("amount")), reason=body.get("reason", ""),
                         user_id=user.id, branch_id=user.branch_id)
    db.add(tx)
    log_change(db, "CashTransaction", tx, branch_id=user.branch_id)
    audit(db, user, "cash_tx", "cash_transaction", tx.id, f"{tx.type} {tx.amount}")
    db.commit()
    return to_dict(tx)


@router.get("/cash/transactions")
def cash_transactions(shift_id: str | None = None, user=Depends(require_permission("cash.view")),
                      db: Session = Depends(get_db)):
    stmt = select(CashTransaction)
    if shift_id:
        stmt = stmt.where(CashTransaction.shift_id == shift_id)
    return [to_dict(x) for x in db.execute(stmt.order_by(CashTransaction.created_at.desc()).limit(300)).scalars()]


@router.post("/expenses")
def add_expense(body: dict, user=Depends(require_permission("cash.edit")), db: Session = Depends(get_db)):
    e = Expense(category=body.get("category", "General"), amount=as_float(body.get("amount")),
                note=body.get("note", ""), user_id=user.id, branch_id=user.branch_id)
    db.add(e)
    log_change(db, "Expense", e, branch_id=user.branch_id)
    audit(db, user, "expense_add", "expense", e.id, str(e.amount))
    db.commit()
    return to_dict(e)


@router.get("/expenses")
def list_expenses(user=Depends(require_permission("cash.view")), db: Session = Depends(get_db)):
    return [to_dict(x) for x in db.execute(select(Expense).order_by(Expense.created_at.desc()).limit(300)).scalars()]


# ---------------- HELD BILLS ----------------
@router.get("/held-bills")
def list_held_bills(user=Depends(current_user), db: Session = Depends(get_db)):
    rows = db.execute(select(HeldBill).order_by(HeldBill.created_at.desc()).limit(100)).scalars()
    out = []
    for h in rows:
        d = to_dict(h)
        d["payload_json"] = json.dumps(h.payload)
        out.append(d)
    return out


@router.post("/held-bills")
def hold_bill(body: dict, user=Depends(current_user), db: Session = Depends(get_db)):
    hold_no = body.get("hold_no") or next_doc_no(db, user.branch_id, "HOLD")
    h = HeldBill(hold_no=hold_no, customer_id=body.get("customer_id"), user_id=user.id,
                 payload=body.get("payload", {}), branch_id=user.branch_id)
    db.add(h)
    db.flush()
    log_change(db, "HeldBill", h, branch_id=user.branch_id)
    db.commit()
    return to_dict(h)


@router.delete("/held-bills/{held_id}")
def delete_held_bill(held_id: str, user=Depends(current_user), db: Session = Depends(get_db)):
    h = db.get(HeldBill, held_id)
    if h:
        db.delete(h)
        db.commit()
    return {"ok": True}


# ---------------- REPORTS ----------------
@router.get("/reports/dashboard")
def dashboard(user=Depends(current_user), db: Session = Depends(get_db)):
    today = utcnow().strftime("%Y-%m-%d")
    stmt = (select(func.coalesce(func.sum(Sale.total), 0), func.count(Sale.id),
                   func.coalesce(func.sum(Sale.discount_total), 0), func.coalesce(func.sum(Sale.tax_total), 0))
            .where(Sale.status == "posted", func.substr(Sale.created_at.cast(String), 1, 10) == today,
                   Sale.branch_id == user.branch_id))
    total, cnt, disc, tax = db.execute(stmt).one()
    wh = _get_warehouse(db, None, user)
    low = db.execute(select(func.count(Product.id)).where(Product.is_active.is_(True),
                     Product.reorder_level > 0)).scalar_one()
    neg = db.execute(select(func.count(StockBalance.id)).where(StockBalance.warehouse_id == wh.id,
                     StockBalance.quantity < 0)).scalar_one()
    return {"today_sales": as_float(total), "today_count": cnt,
            "today_discount": as_float(disc), "today_tax": as_float(tax),
            "low_stock": low, "negative_stock": neg,
            "products": db.execute(select(func.count(Product.id)).where(Product.is_active.is_(True))).scalar_one(),
            "customers": db.execute(select(func.count(Customer.id)).where(Customer.is_active.is_(True))).scalar_one(),
            "warehouse_id": wh.id}


@router.get("/reports/sales")
def sales_report(date_from: str, date_to: str, user=Depends(require_permission("reports.view")),
                 db: Session = Depends(get_db)):
    rows = db.execute(select(func.substr(Sale.created_at.cast(String), 1, 10).label("day"),
                             func.count(Sale.id).label("bills"),
                             func.coalesce(func.sum(Sale.total), 0).label("total"),
                             func.coalesce(func.sum(Sale.discount_total), 0).label("discount"),
                             func.coalesce(func.sum(Sale.tax_total), 0).label("tax"))
                      .where(Sale.status == "posted",
                             func.substr(Sale.created_at.cast(String), 1, 10).between(date_from, date_to),
                             Sale.branch_id == user.branch_id)
                      .group_by("day").order_by("day")).all()
    return [{"day": d, "bills": b, "total": as_float(t), "discount": as_float(disc), "tax": as_float(tax)}
            for d, b, t, disc, tax in rows]


@router.get("/reports/products")
def product_sales_report(date_from: str, date_to: str, user=Depends(require_permission("reports.view")),
                         db: Session = Depends(get_db)):
    rows = db.execute(select(Product.sku, Product.name, func.sum(SaleItem.quantity).label("qty"),
                             func.sum(SaleItem.line_total).label("total"))
                      .join(SaleItem, SaleItem.product_id == Product.id)
                      .join(Sale, Sale.id == SaleItem.sale_id)
                      .where(Sale.status == "posted",
                             func.substr(Sale.created_at.cast(String), 1, 10).between(date_from, date_to),
                             Sale.branch_id == user.branch_id)
                      .group_by(Product.id).order_by(func.sum(SaleItem.line_total).desc()).limit(300)).all()
    return [{"sku": sku or "", "name": name, "qty": as_float(q), "total": as_float(t)}
            for sku, name, q, t in rows]


@router.get("/reports/valuation")
def stock_valuation(warehouse_id: str | None = None, user=Depends(require_permission("reports.view")),
                    db: Session = Depends(get_db)):
    wh = _get_warehouse(db, warehouse_id, user)
    rows = db.execute(select(Product.sku, Product.name, Product.cost_price,
                             func.coalesce(StockBalance.quantity, 0))
                      .outerjoin(StockBalance, (StockBalance.product_id == Product.id) &
                                 (StockBalance.warehouse_id == wh.id))
                      .where(Product.is_active.is_(True)).order_by(Product.name)).all()
    return [{"sku": sku, "name": name, "qty": as_float(q), "cost_price": as_float(c),
             "value": as_float(q) * as_float(c)} for sku, name, c, q in rows]


# ---------------- BACKUP ----------------
@router.get("/backups")
def list_backups(user=Depends(require_permission("settings.view")), db: Session = Depends(get_db)):
    return [to_dict(x) for x in db.execute(select(BackupRecord).order_by(BackupRecord.created_at.desc())
                                           .limit(50)).scalars()]


@router.post("/backups")
def create_backup(body: dict, user=Depends(require_permission("settings.edit")), db: Session = Depends(get_db)):
    """PostgreSQL pg_dump when configured, else SQLite backup API; returns dump file path on server."""
    from ..config import DATABASE_URL
    from ..database import engine
    import sqlite3
    path = body.get("path") or str(os.path.join(os.path.expanduser("~"), ".raypos",
                                                "backups", f"raypos-{utcnow():%Y%m%d-%H%M%S}." +
                                                ("dump" if "postgres" in DATABASE_URL else "db")))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    note = ""
    try:
        if "postgres" in DATABASE_URL:
            with open(path, "wb") as f:
                subprocess.run(["pg_dump", DATABASE_URL], stdout=f, stderr=subprocess.PIPE, check=True)
            note = "pg_dump"
        else:
            src = engine.url.database
            dst = sqlite3.connect(path)
            sqlite3.connect(src).backup(dst)
            dst.close()
            note = "sqlite_backup_api"
        rec = BackupRecord(path=path, status="ok", note=note, user_id=user.id, branch_id=user.branch_id)
        db.add(rec)
        audit(db, user, "backup", "backup", path, note)
        db.commit()
        return to_dict(rec)
    except Exception as exc:
        rec = BackupRecord(path=path, status="failed", note=str(exc)[:500], user_id=user.id,
                           branch_id=user.branch_id)
        db.add(rec)
        db.commit()
        raise HTTPException(500, f"Backup failed: {exc}")
