"""RAY POS v1.0 — central PostgreSQL/SQLAlchemy schema (UUID IDs, branch scoping, sync ledger)."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import (String, Boolean, Integer, Numeric, DateTime, Text, JSON, ForeignKey,
                        UniqueConstraint, Index, CheckConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from database import Base


def uid() -> str:
    return str(uuid.uuid4())


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Entity(Base):
    """UUID primary key, branch ownership, sync metadata."""
    __abstract__ = True
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    branch_id: Mapped[str | None] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    node_id: Mapped[str] = mapped_column(String(64), default="MAIN")
    version: Mapped[int] = mapped_column(Integer, default=1)


class Company(Base):
    __tablename__ = "companies"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(200))
    currency: Mapped[str] = mapped_column(String(10), default="LKR")
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Colombo")
    language: Mapped[str] = mapped_column(String(10), default="en")
    theme: Mapped[str] = mapped_column(String(10), default="light")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Branch(Entity):
    __tablename__ = "branches"
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    address: Mapped[str] = mapped_column(Text, default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("code", name="uq_branch_code"),)


class Warehouse(Entity):
    __tablename__ = "warehouses"
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"))
    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("branch_id", "code", name="uq_warehouse_branch_code"),)


class Role(Entity):
    __tablename__ = "roles"
    name: Mapped[str] = mapped_column(String(80), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")


class Permission(Entity):
    __tablename__ = "permissions"
    code: Mapped[str] = mapped_column(String(80), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")


class RolePermission(Base):
    __tablename__ = "role_permissions"
    role_id: Mapped[str] = mapped_column(String(36), ForeignKey("roles.id"), primary_key=True)
    permission_id: Mapped[str] = mapped_column(String(36), ForeignKey("permissions.id"), primary_key=True)


class User(Entity):
    __tablename__ = "users"
    username: Mapped[str] = mapped_column(String(80), unique=True)
    full_name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(200))
    role_id: Mapped[str] = mapped_column(String(36), ForeignKey("roles.id"))
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    role_name: Mapped[str] = mapped_column(String(80), default="Cashier")


class UserBranchAccess(Base):
    __tablename__ = "user_branch_access"
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"), primary_key=True)
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"), primary_key=True)


class AuditLog(Entity):
    __tablename__ = "audit_logs"
    user_id: Mapped[str | None] = mapped_column(String(36))
    username: Mapped[str] = mapped_column(String(80), default="")
    action: Mapped[str] = mapped_column(String(80))
    entity: Mapped[str] = mapped_column(String(80), default="")
    entity_id: Mapped[str] = mapped_column(String(80), default="")
    details: Mapped[str] = mapped_column(Text, default="")


class Category(Entity):
    __tablename__ = "categories"
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")


class Brand(Entity):
    __tablename__ = "brands"
    name: Mapped[str] = mapped_column(String(200))


class Unit(Entity):
    __tablename__ = "units"
    name: Mapped[str] = mapped_column(String(80))
    symbol: Mapped[str] = mapped_column(String(20), default="")


class Product(Entity):
    __tablename__ = "products"
    sku: Mapped[str] = mapped_column(String(80))
    barcode: Mapped[str] = mapped_column(String(80), default="", index=True)
    name: Mapped[str] = mapped_column(String(300), index=True)
    category_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("categories.id"))
    brand_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("brands.id"))
    unit_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("units.id"))
    cost_price: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    retail_price: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    wholesale_price: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    special_price: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    tax_rate: Mapped[float] = mapped_column(Numeric(6, 2), default=0)
    reorder_level: Mapped[float] = mapped_column(Numeric(18, 3), default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("sku", name="uq_product_sku"),)


class ProductBarcode(Entity):
    __tablename__ = "product_barcodes"
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"), index=True)
    barcode: Mapped[str] = mapped_column(String(80), unique=True)


class ProductPrice(Entity):
    __tablename__ = "product_prices"
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"), index=True)
    price_level: Mapped[str] = mapped_column(String(20))
    price: Mapped[float] = mapped_column(Numeric(18, 2))
    __table_args__ = (UniqueConstraint("product_id", "price_level", name="uq_product_price_level"),)


class StockBalance(Entity):
    __tablename__ = "stock_balances"
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"))
    warehouse_id: Mapped[str] = mapped_column(String(36), ForeignKey("warehouses.id"))
    quantity: Mapped[float] = mapped_column(Numeric(18, 3), default=0)
    __table_args__ = (UniqueConstraint("product_id", "warehouse_id", name="uq_stock_balance"),
                      Index("ix_stock_prod_wh", "product_id", "warehouse_id"))


class StockMovement(Entity):
    __tablename__ = "stock_movements"
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"))
    warehouse_id: Mapped[str] = mapped_column(String(36), ForeignKey("warehouses.id"))
    movement_type: Mapped[str] = mapped_column(String(40))
    quantity: Mapped[float] = mapped_column(Numeric(18, 3))
    ref_type: Mapped[str | None] = mapped_column(String(40))
    ref_id: Mapped[str | None] = mapped_column(String(36))
    note: Mapped[str] = mapped_column(Text, default="")
    user_id: Mapped[str | None] = mapped_column(String(36))
    __table_args__ = (Index("ix_stock_move_prod_wh_time", "product_id", "warehouse_id", "created_at"),)


class Customer(Entity):
    __tablename__ = "customers"
    name: Mapped[str] = mapped_column(String(200), index=True)
    phone: Mapped[str] = mapped_column(String(40), default="", index=True)
    email: Mapped[str] = mapped_column(String(200), default="")
    address: Mapped[str] = mapped_column(Text, default="")
    price_level: Mapped[str] = mapped_column(String(20), default="retail")
    credit_limit: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Supplier(Entity):
    __tablename__ = "suppliers"
    name: Mapped[str] = mapped_column(String(200), index=True)
    phone: Mapped[str] = mapped_column(String(40), default="", index=True)
    email: Mapped[str] = mapped_column(String(200), default="")
    address: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class DocumentSequence(Entity):
    """Concurrency-safe per-branch document numbering (locked FOR UPDATE at checkout)."""
    __tablename__ = "document_sequences"
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"))
    doc_type: Mapped[str] = mapped_column(String(20))
    prefix: Mapped[str] = mapped_column(String(20))
    next_no: Mapped[int] = mapped_column(Integer, default=1)
    __table_args__ = (UniqueConstraint("branch_id", "doc_type", name="uq_branch_doctype"),)


class Sale(Entity):
    __tablename__ = "sales"
    invoice_no: Mapped[str] = mapped_column(String(40), index=True)
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"))
    warehouse_id: Mapped[str] = mapped_column(String(36), ForeignKey("warehouses.id"))
    customer_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("customers.id"))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(20), default="posted")
    subtotal: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    discount_total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    tax_total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    paid_total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    change_total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    tax_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(Text, default="")
    __table_args__ = (UniqueConstraint("branch_id", "invoice_no", name="uq_branch_invoice"),)


class SaleItem(Entity):
    __tablename__ = "sale_items"
    sale_id: Mapped[str] = mapped_column(String(36), ForeignKey("sales.id"), index=True)
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"))
    description: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[float] = mapped_column(Numeric(18, 3))
    unit_price: Mapped[float] = mapped_column(Numeric(18, 2))
    discount: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    tax_rate: Mapped[float] = mapped_column(Numeric(6, 2), default=0)
    tax_amount: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    line_total: Mapped[float] = mapped_column(Numeric(18, 2))
    price_level: Mapped[str] = mapped_column(String(20), default="retail")


class SalePayment(Entity):
    __tablename__ = "sale_payments"
    sale_id: Mapped[str] = mapped_column(String(36), ForeignKey("sales.id"), index=True)
    method: Mapped[str] = mapped_column(String(30))
    amount: Mapped[float] = mapped_column(Numeric(18, 2))
    reference: Mapped[str] = mapped_column(String(120), default="")


class SaleTax(Entity):
    __tablename__ = "sale_taxes"
    sale_id: Mapped[str] = mapped_column(String(36), ForeignKey("sales.id"), index=True)
    tax_name: Mapped[str] = mapped_column(String(80), default="Tax")
    rate: Mapped[float] = mapped_column(Numeric(6, 2), default=0)
    amount: Mapped[float] = mapped_column(Numeric(18, 2))


class SalesReturn(Entity):
    __tablename__ = "sales_returns"
    return_no: Mapped[str] = mapped_column(String(40))
    sale_id: Mapped[str] = mapped_column(String(36), ForeignKey("sales.id"))
    customer_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("customers.id"))
    user_id: Mapped[str] = mapped_column(String(36))
    reason: Mapped[str] = mapped_column(Text, default="")
    total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    status: Mapped[str] = mapped_column(String(20), default="posted")


class SalesReturnItem(Entity):
    __tablename__ = "sales_return_items"
    return_id: Mapped[str] = mapped_column(String(36), ForeignKey("sales_returns.id"), index=True)
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"))
    quantity: Mapped[float] = mapped_column(Numeric(18, 3))
    unit_price: Mapped[float] = mapped_column(Numeric(18, 2))
    line_total: Mapped[float] = mapped_column(Numeric(18, 2))
    condition_note: Mapped[str] = mapped_column(Text, default="")


class PurchaseOrder(Entity):
    __tablename__ = "purchase_orders"
    po_no: Mapped[str] = mapped_column(String(40))
    supplier_id: Mapped[str] = mapped_column(String(36), ForeignKey("suppliers.id"))
    status: Mapped[str] = mapped_column(String(20), default="draft")
    total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    note: Mapped[str] = mapped_column(Text, default="")


class PurchaseOrderItem(Entity):
    __tablename__ = "purchase_order_items"
    po_id: Mapped[str] = mapped_column(String(36), ForeignKey("purchase_orders.id"), index=True)
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"))
    quantity: Mapped[float] = mapped_column(Numeric(18, 3))
    unit_cost: Mapped[float] = mapped_column(Numeric(18, 2))
    line_total: Mapped[float] = mapped_column(Numeric(18, 2))


class GoodsReceipt(Entity):
    __tablename__ = "goods_receipts"
    grn_no: Mapped[str] = mapped_column(String(40))
    po_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("purchase_orders.id"))
    supplier_id: Mapped[str] = mapped_column(String(36), ForeignKey("suppliers.id"))
    warehouse_id: Mapped[str] = mapped_column(String(36), ForeignKey("warehouses.id"))
    status: Mapped[str] = mapped_column(String(20), default="posted")
    total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    note: Mapped[str] = mapped_column(Text, default="")


class GoodsReceiptItem(Entity):
    __tablename__ = "goods_receipt_items"
    grn_id: Mapped[str] = mapped_column(String(36), ForeignKey("goods_receipts.id"), index=True)
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"))
    quantity: Mapped[float] = mapped_column(Numeric(18, 3))
    unit_cost: Mapped[float] = mapped_column(Numeric(18, 2))
    line_total: Mapped[float] = mapped_column(Numeric(18, 2))


class PurchaseInvoice(Entity):
    __tablename__ = "purchase_invoices"
    pi_no: Mapped[str] = mapped_column(String(40))
    supplier_id: Mapped[str] = mapped_column(String(36), ForeignKey("suppliers.id"))
    grn_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("goods_receipts.id"))
    total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    paid_total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    status: Mapped[str] = mapped_column(String(20), default="posted")


class PurchaseInvoiceItem(Entity):
    __tablename__ = "purchase_invoice_items"
    pi_id: Mapped[str] = mapped_column(String(36), ForeignKey("purchase_invoices.id"), index=True)
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"))
    quantity: Mapped[float] = mapped_column(Numeric(18, 3))
    unit_cost: Mapped[float] = mapped_column(Numeric(18, 2))
    line_total: Mapped[float] = mapped_column(Numeric(18, 2))


class SupplierPayment(Entity):
    __tablename__ = "supplier_payments"
    supplier_id: Mapped[str] = mapped_column(String(36), ForeignKey("suppliers.id"))
    pi_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("purchase_invoices.id"))
    amount: Mapped[float] = mapped_column(Numeric(18, 2))
    method: Mapped[str] = mapped_column(String(30), default="cash")
    reference: Mapped[str] = mapped_column(String(120), default="")


class PurchaseReturn(Entity):
    __tablename__ = "purchase_returns"
    pr_no: Mapped[str] = mapped_column(String(40))
    supplier_id: Mapped[str] = mapped_column(String(36), ForeignKey("suppliers.id"))
    pi_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("purchase_invoices.id"))
    reason: Mapped[str] = mapped_column(Text, default="")
    total: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    status: Mapped[str] = mapped_column(String(20), default="posted")


class PurchaseReturnItem(Entity):
    __tablename__ = "purchase_return_items"
    pr_id: Mapped[str] = mapped_column(String(36), ForeignKey("purchase_returns.id"), index=True)
    product_id: Mapped[str] = mapped_column(String(36), ForeignKey("products.id"))
    quantity: Mapped[float] = mapped_column(Numeric(18, 3))
    unit_cost: Mapped[float] = mapped_column(Numeric(18, 2))
    line_total: Mapped[float] = mapped_column(Numeric(18, 2))


class CashRegister(Entity):
    __tablename__ = "cash_registers"
    name: Mapped[str] = mapped_column(String(120))
    branch_id: Mapped[str] = mapped_column(String(36), ForeignKey("branches.id"))


class CashShift(Entity):
    __tablename__ = "cash_shifts"
    register_id: Mapped[str] = mapped_column(String(36), ForeignKey("cash_registers.id"))
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id"))
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opening_float: Mapped[float] = mapped_column(Numeric(18, 2), default=0)
    closing_cash: Mapped[float | None] = mapped_column(Numeric(18, 2))
    expected_cash: Mapped[float | None] = mapped_column(Numeric(18, 2))
    variance: Mapped[float | None] = mapped_column(Numeric(18, 2))
    status: Mapped[str] = mapped_column(String(20), default="open")
    note: Mapped[str] = mapped_column(Text, default="")


class CashTransaction(Entity):
    __tablename__ = "cash_transactions"
    shift_id: Mapped[str] = mapped_column(String(36), ForeignKey("cash_shifts.id"), index=True)
    type: Mapped[str] = mapped_column(String(20))
    amount: Mapped[float] = mapped_column(Numeric(18, 2))
    reason: Mapped[str] = mapped_column(Text, default="")
    user_id: Mapped[str] = mapped_column(String(36))


class ExpenseCategory(Entity):
    __tablename__ = "expense_categories"
    name: Mapped[str] = mapped_column(String(120))


class Expense(Entity):
    __tablename__ = "expenses"
    category: Mapped[str] = mapped_column(String(120), default="General")
    amount: Mapped[float] = mapped_column(Numeric(18, 2))
    note: Mapped[str] = mapped_column(Text, default="")
    user_id: Mapped[str | None] = mapped_column(String(36))


class BankAccount(Entity):
    __tablename__ = "bank_accounts"
    name: Mapped[str] = mapped_column(String(120))
    bank_name: Mapped[str] = mapped_column(String(120), default="")
    account_no: Mapped[str] = mapped_column(String(80), default="")
    balance: Mapped[float] = mapped_column(Numeric(18, 2), default=0)


class BankTransaction(Entity):
    __tablename__ = "bank_transactions"
    bank_account_id: Mapped[str] = mapped_column(String(36), ForeignKey("bank_accounts.id"))
    type: Mapped[str] = mapped_column(String(20))
    amount: Mapped[float] = mapped_column(Numeric(18, 2))
    ref: Mapped[str] = mapped_column(String(120), default="")
    note: Mapped[str] = mapped_column(Text, default="")


class HeldBill(Entity):
    __tablename__ = "held_bills"
    hold_no: Mapped[str] = mapped_column(String(40))
    customer_id: Mapped[str | None] = mapped_column(String(36))
    user_id: Mapped[str] = mapped_column(String(36))
    payload: Mapped[dict] = mapped_column(JSON)


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    branch_id: Mapped[str | None] = mapped_column(String(36), index=True)


class DocumentTemplate(Entity):
    """Editable 80mm/58mm receipt and A4 invoice layout templates."""
    __tablename__ = "document_templates"
    name: Mapped[str] = mapped_column(String(120))
    doc_type: Mapped[str] = mapped_column(String(20))   # receipt_80mm, receipt_58mm, invoice_a4
    branch_id: Mapped[str | None] = mapped_column(String(36))
    header_html: Mapped[str] = mapped_column(Text, default="")
    footer_html: Mapped[str] = mapped_column(Text, default="")
    body_html: Mapped[str] = mapped_column(Text, default="")  # full custom HTML when use_custom_html=true
    use_custom_html: Mapped[bool] = mapped_column(Boolean, default=False)
    show_logo: Mapped[bool] = mapped_column(Boolean, default=False)
    logo_path: Mapped[str] = mapped_column(String(500), default="")
    show_tax: Mapped[bool] = mapped_column(Boolean, default=True)
    show_cashier: Mapped[bool] = mapped_column(Boolean, default=True)
    show_sku: Mapped[bool] = mapped_column(Boolean, default=False)
    show_discount_column: Mapped[bool] = mapped_column(Boolean, default=True)
    show_signature: Mapped[bool] = mapped_column(Boolean, default=False)
    margin_mm: Mapped[float] = mapped_column(Numeric(5, 1), default=2)
    font_size: Mapped[int] = mapped_column(Integer, default=10)
    copies: Mapped[int] = mapped_column(Integer, default=1)
    auto_print: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Device(Entity):
    """Per-workstation printer, drawer, language and theme configuration."""
    __tablename__ = "devices"
    name: Mapped[str] = mapped_column(String(150))
    device_type: Mapped[str] = mapped_column(String(40), default="workstation")
    branch_id: Mapped[str | None] = mapped_column(String(36))
    receipt_printer: Mapped[str] = mapped_column(String(250), default="")
    a4_printer: Mapped[str] = mapped_column(String(250), default="")
    paper_size: Mapped[str] = mapped_column(String(20), default="80mm")
    drawer_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    drawer_command: Mapped[str] = mapped_column(String(40), default="ESC/POS")
    drawer_port: Mapped[str] = mapped_column(String(120), default="")
    theme: Mapped[str] = mapped_column(String(10), default="light")
    language: Mapped[str] = mapped_column(String(10), default="en")
    config: Mapped[dict] = mapped_column(JSON, default=dict)


class PrintJob(Entity):
    __tablename__ = "print_jobs"
    sale_id: Mapped[str | None] = mapped_column(String(36))
    invoice_no: Mapped[str] = mapped_column(String(40), default="")
    doc_type: Mapped[str] = mapped_column(String(20))
    printer_name: Mapped[str] = mapped_column(String(250), default="")
    device_id: Mapped[str | None] = mapped_column(String(36))
    user_id: Mapped[str | None] = mapped_column(String(36))
    branch_id: Mapped[str | None] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(20), default="sent")
    copies: Mapped[int] = mapped_column(Integer, default=1)
    error: Mapped[str] = mapped_column(Text, default="")


class BackupRecord(Entity):
    __tablename__ = "backup_records"
    path: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20), default="ok")
    note: Mapped[str] = mapped_column(Text, default="")
    user_id: Mapped[str | None] = mapped_column(String(36))


class SyncChange(Entity):
    """Append-only change log used for branch-to-branch replication."""
    __tablename__ = "sync_changes"
    entity_type: Mapped[str] = mapped_column(String(60), index=True)
    entity_id: Mapped[str] = mapped_column(String(36), index=True)
    operation: Mapped[str] = mapped_column(String(20), default="upsert")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    branch_id: Mapped[str | None] = mapped_column(String(36), index=True)
    source_node: Mapped[str] = mapped_column(String(64), default="MAIN")
    applied: Mapped[bool] = mapped_column(Boolean, default=True)
    conflict: Mapped[bool] = mapped_column(Boolean, default=False)
    conflict_reason: Mapped[str] = mapped_column(Text, default="")


class SyncJob(Entity):
    __tablename__ = "sync_jobs"
    direction: Mapped[str] = mapped_column(String(20))   # push / pull
    peer_node: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(20), default="completed")
    changes_count: Mapped[int] = mapped_column(Integer, default=0)
    conflicts_count: Mapped[int] = mapped_column(Integer, default=0)
    cursor: Mapped[str] = mapped_column(String(64), default="")
    details: Mapped[str] = mapped_column(Text, default="")
