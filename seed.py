"""Initial schema + first-run admin/branch/layout seed."""
from sqlalchemy import select
from database import Base, engine, SessionLocal
from models import (Company, Branch, Warehouse, Role, Permission, RolePermission, User,
                     CashRegister, DocumentSequence, DocumentTemplate, Device, AppSetting,
                     Category, Unit, ExpenseCategory)
from security import hash_password
from config import SERVER_NODE_ID

PERMISSIONS = [
    ("products.view", "View products"), ("products.edit", "Create/edit products"),
    ("stock.view", "View stock"), ("stock.adjust", "Adjust stock"),
    ("sales.view", "View sales"), ("sales.post", "Post sales"),
    ("sales.discount", "Authorized discount"), ("sales.void", "Void posted sale"),
    ("sales.return", "Process sales return"),
    ("purchases.view", "View purchases"), ("purchases.edit", "Record purchases"),
    ("cash.view", "View cash"), ("cash.edit", "Open/close shifts, cash in/out"),
    ("reports.view", "View reports"), ("settings.view", "View settings"),
    ("settings.edit", "Change settings"), ("users.edit", "Manage users"),
    ("sync.run", "Run branch synchronization"),
]


def seed():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if db.execute(select(Company)).scalars().first() is None:
            db.add(Company(name="RAY POS Business", currency="LKR", timezone="Asia/Colombo"))
            db.flush()
        branch = db.execute(select(Branch)).scalars().first()
        if branch is None:
            branch = Branch(code="MAIN", name="Main Branch", address="", phone="")
            db.add(branch); db.flush()
        if db.execute(select(Warehouse)).scalars().first() is None:
            db.add(Warehouse(branch_id=branch.id, code="WH-MAIN", name="Main Warehouse"))
            db.flush()
        perms = {}
        for code, desc in PERMISSIONS:
            p = db.execute(select(Permission).where(Permission.code == code)).scalar_one_or_none()
            if not p:
                p = Permission(code=code, description=desc)
                db.add(p); db.flush()
            perms[code] = p.id
        roles = {}
        for name, desc in [("Admin", "Full system access"), ("Manager", "Management access"),
                           ("Cashier", "POS and sales access")]:
            r = db.execute(select(Role).where(Role.name == name)).scalar_one_or_none()
            if not r:
                r = Role(name=name, description=desc)
                db.add(r); db.flush()
            roles[name] = r.id
        all_codes = list(perms)
        manager_codes = [c for c in all_codes if c not in ("users.edit", "sales.void")]
        cashier_codes = ["products.view", "stock.view", "sales.view", "sales.post", "cash.view", "reports.view"]
        for role_name, codes in [("Admin", all_codes), ("Manager", manager_codes), ("Cashier", cashier_codes)]:
            existing = {x[0] for x in db.execute(select(RolePermission.permission_id)
                                                 .where(RolePermission.role_id == roles[role_name])).all()}
            for code in codes:
                if perms[code] not in existing:
                    db.add(RolePermission(role_id=roles[role_name], permission_id=perms[code]))
        if db.execute(select(User).where(User.username == "admin")).scalar_one_or_none() is None:
            db.add(User(username="admin", full_name="Administrator",
                        password_hash=hash_password("admin123"),
                        role_id=roles["Admin"], role_name="Admin", branch_id=branch.id))
        if db.execute(select(CashRegister)).scalars().first() is None:
            db.add(CashRegister(name="Main Counter", branch_id=branch.id))
        for dt, prefix in [("INV", "INV"), ("SRN", "SRN"), ("PO", "PO"), ("GRN", "GRN"),
                           ("PI", "PI"), ("PRN", "PRN"), ("HOLD", "HOLD")]:
            if db.execute(select(DocumentSequence).where(DocumentSequence.branch_id == branch.id,
                                                         DocumentSequence.doc_type == dt)).scalar_one_or_none() is None:
                db.add(DocumentSequence(branch_id=branch.id, doc_type=dt, prefix=prefix, next_no=1))
        defaults = {
            "tax_enabled": "0", "default_tax_rate": "0", "negative_stock_allowed": "1",
            "company_name": "RAY POS Business", "company_address": "", "company_phone": "",
            "company_email": "", "receipt_footer": "Thank you! Come again.",
            "language": "en", "theme": "light", "default_paper": "80mm",
        }
        from .models import AppSetting
        for k, v in defaults.items():
            if db.execute(select(AppSetting).where(AppSetting.key == k, AppSetting.branch_id.is_(None))).scalar_one_or_none() is None:
                db.add(AppSetting(key=k, value=v))
        # Document layout templates
        for doc_type, name, font in [("receipt_80mm", "80mm Thermal Receipt", 10),
                                     ("receipt_58mm", "58mm Thermal Receipt", 9),
                                     ("invoice_a4", "A4 Invoice", 11)]:
            if db.execute(select(DocumentTemplate).where(DocumentTemplate.doc_type == doc_type,
                                                         DocumentTemplate.branch_id.is_(None))).scalar_one_or_none() is None:
                db.add(DocumentTemplate(name=name, doc_type=doc_type, branch_id=None,
                                        header_html="{{company_name}}<br>{{company_address}}<br>Tel: {{company_phone}}",
                                        footer_html="{{footer}}<br>Powered by RAY POS",
                                        show_tax=True, show_cashier=True, show_discount_column=True,
                                        font_size=font, copies=1, auto_print=False))
        if db.execute(select(Device).where(Device.name == SERVER_NODE_ID)).scalar_one_or_none() is None:
            db.add(Device(name=SERVER_NODE_ID, device_type="server", branch_id=branch.id,
                          receipt_printer="", a4_printer="", paper_size="80mm"))
        for tbl, names in [(Category, ["General", "Beverages", "Groceries", "Electronics"]),
                           (Unit, ["Piece", "Pack", "Kg", "Litre"]),
                           (ExpenseCategory, ["General", "Transport", "Utilities", "Rent", "Other"])]:
            for n in names:
                if db.execute(select(tbl).where(tbl.name == n)).scalar_one_or_none() is None:
                    db.add(tbl(name=n))
        db.commit()
    finally:
        db.close()
