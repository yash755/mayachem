# app.py (secure + mobile tweaks + SP override fix)
import io
import csv
import os
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
from typing import Optional
from sqlalchemy import func

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    send_file,
    session,
    render_template_string,
    jsonify,
    json
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text, func

# -----------------------------------------------------------------------------
# Config / DB
# -----------------------------------------------------------------------------
db = SQLAlchemy()
KG_PER_TON = 1000.0


EXPENSE_CATEGORIES = [
    "CNG",
    "Labour",
    "Loading / Unloading",
    "Transport",
    "Office Rent",
    "Electricity",
    "Phone / Internet",
    "Repair & Maintenance",
    "Packaging",
    "Food / Tea",
    "Miscellaneous"
]


def create_app(test_config: Optional[dict] = None) -> Flask:
    app = Flask(__name__, static_folder="static", template_folder="templates")

    # default config (allow overrides via test_config or env)
    db_uri = (
        test_config.get("DATABASE_URL")
        if test_config and "DATABASE_URL" in test_config
        else os.environ.get("DATABASE_URL", "sqlite:///hcl_sales.db")
    )
    app.config.from_mapping(
        SQLALCHEMY_DATABASE_URI=db_uri,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SECRET_KEY=os.environ.get("SECRET_KEY", "change-this-key"),
        PERMANENT_SESSION_LIFETIME=timedelta(days=int(os.environ.get("SESSION_DAYS", "30"))),
    )

    if test_config:
        app.config.update(test_config)

    db.init_app(app)

    # create tables automatically for local dev
    with app.app_context():
        db.create_all()
        
        # Ensure is_given column exists on expense table (for production migrations)
        try:
            db.session.execute(text("ALTER TABLE expense ADD COLUMN is_given BOOLEAN DEFAULT 0 NOT NULL;"))
            db.session.execute(text("UPDATE expense SET is_given = 1;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        # Ensure cash_ledger migration columns exist
        try:
            db.session.execute(text("ALTER TABLE cash_ledger ADD COLUMN expense_id INTEGER REFERENCES expense(id);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE cash_ledger ADD COLUMN employee_id INTEGER REFERENCES employee(id);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        # Ensure white/black tracking columns exist (strictly non-destructive to existing amounts & current_stock_kg)
        try:
            db.session.execute(text("ALTER TABLE client ADD COLUMN is_black BOOLEAN DEFAULT 0 NOT NULL;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE client ADD COLUMN custom_order_cycle_days INTEGER;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE client ADD COLUMN followup_snooze_until DATE;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE client ADD COLUMN followup_muted BOOLEAN DEFAULT 0 NOT NULL;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE client ADD COLUMN state VARCHAR(80);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE client ADD COLUMN state_code VARCHAR(10);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE client ADD COLUMN shipping_address TEXT;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE client ADD COLUMN shipping_state VARCHAR(80);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE client ADD COLUMN shipping_state_code VARCHAR(10);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE sale ADD COLUMN is_black BOOLEAN DEFAULT 0 NOT NULL;"))
            db.session.execute(text("UPDATE sale SET is_black = 1 WHERE sale_type = 'black_bill';"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE quick_sale_entry ADD COLUMN direction VARCHAR(10) DEFAULT 'reduce' NOT NULL;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE quick_sale_entry ADD COLUMN note VARCHAR(300);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE product ADD COLUMN white_stock_kg FLOAT DEFAULT 0.0 NOT NULL;"))
            db.session.execute(text("UPDATE product SET white_stock_kg = current_stock_kg;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE product ADD COLUMN hsn_code VARCHAR(32);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE product ADD COLUMN gst_rate FLOAT DEFAULT 18.0 NOT NULL;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE challan ADD COLUMN vehicle_no VARCHAR(64);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE cash_memo ADD COLUMN is_settled BOOLEAN DEFAULT 0 NOT NULL;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE cash_memo_item ADD COLUMN item_date DATE;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE cash_memo_item ADD COLUMN sale_id INTEGER;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        # Sync any Sale whose stored grand_total is stale compared to its SaleItems
        try:
            fixed_sales = 0
            for s in Sale.query.all():
                if not s.items:
                    continue
                exp_sub = round(sum(float(it.selling_rate_per_kg or 0.0) * float(it.quantity_kg or 0.0) for it in s.items), 2)
                exp_gst = round(sum((float(it.selling_rate_per_kg or 0.0) * float(it.quantity_kg or 0.0)) * (float(it.gst_percent or 0.0) / 100.0) for it in s.items), 2)
                existing_gst = round(float(s.cgst_amount or 0.0) + float(s.sgst_amount or 0.0) + float(s.igst_amount or 0.0), 2)
                if exp_gst == 0.0 and existing_gst > 0.0 and abs(float(s.subtotal or 0.0) - exp_sub) <= 0.01:
                    continue
                exp_grand = round(exp_sub + exp_gst, 2)
                if abs(float(s.grand_total or 0.0) - exp_grand) > 0.01 or abs(float(s.subtotal or 0.0) - exp_sub) > 0.01:
                    s.subtotal = exp_sub
                    s.cgst_amount = round(exp_gst / 2.0, 2)
                    s.sgst_amount = round(exp_gst / 2.0, 2)
                    s.igst_amount = 0.0
                    s.grand_total = exp_grand
                    fixed_sales += 1
            if fixed_sales:
                db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE tax_invoice ADD COLUMN linked_sale_id INTEGER;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE tax_invoice ADD COLUMN is_cancelled BOOLEAN DEFAULT 0 NOT NULL;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE tax_invoice ADD COLUMN cancel_reason VARCHAR(300);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE tax_invoice_item ADD COLUMN cost_rate FLOAT;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE lead ADD COLUMN google_maps_link VARCHAR(1024);"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        # If cash_memo.memo_no was created as NOT NULL earlier, rebuild table cleanly so memo_no is optional
        try:
            cols = db.session.execute(text("PRAGMA table_info(cash_memo);")).fetchall()
            memo_no_col = next((c for c in cols if c[1] == "memo_no"), None)
            if memo_no_col and memo_no_col[3] == 1:  # notnull == 1
                db.session.execute(text("ALTER TABLE cash_memo RENAME TO cash_memo_old;"))
                db.session.execute(text(
                    "CREATE TABLE cash_memo ("
                    "id INTEGER PRIMARY KEY, "
                    "memo_no VARCHAR(64), "
                    "memo_date DATE NOT NULL, "
                    "customer_name VARCHAR(200) NOT NULL, "
                    "company_name VARCHAR(160) NOT NULL, "
                    "mobile VARCHAR(40), "
                    "grand_total FLOAT NOT NULL, "
                    "created_at DATETIME)"
                ))
                db.session.execute(text(
                    "INSERT INTO cash_memo (id, memo_no, memo_date, customer_name, company_name, mobile, grand_total, created_at) "
                    "SELECT id, memo_no, memo_date, customer_name, company_name, mobile, grand_total, created_at FROM cash_memo_old;"
                ))
                db.session.execute(text("DROP TABLE cash_memo_old;"))
                db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE cash_memo ADD COLUMN linked_sale_id INTEGER;"))
            db.session.commit()
        except Exception:
            db.session.rollback()

        try:
            db.session.execute(text("ALTER TABLE purchase_bill ADD COLUMN linked_purchase_id INTEGER;"))
            db.session.commit()
        except Exception:
            db.session.rollback()
        
        # Seed ExpenseCategory if empty
        if ExpenseCategory.query.count() == 0:
            for cat_name in EXPENSE_CATEGORIES:
                db.session.add(ExpenseCategory(name=cat_name))
            db.session.commit()

        # Seed ProductBatch for existing products if ProductBatch is empty
        if ProductBatch.query.count() == 0:
            for p in Product.query.all():
                if p.current_stock_kg != 0:
                    batch = ProductBatch(
                        product_id=p.id,
                        rate=p.valuation_rate or 0.0,
                        quantity_kg=p.current_stock_kg
                    )
                    db.session.add(batch)
            db.session.commit()

        # Re-open any loans that were prematurely auto-closed while still having an outstanding balance
        premature_closed = Loan.query.filter_by(is_closed=True).all()
        reopened_any = False
        for l in premature_closed:
            if l.outstanding() > 0:
                l.is_closed = False
                reopened_any = True
        if reopened_any:
            db.session.commit()

    register_routes(app)
    register_cli(app)

    from mcp_server import create_mcp_blueprint
    app.register_blueprint(create_mcp_blueprint({
        "db": db,
        "AppSetting": AppSetting,
        "CashLedger": CashLedger,
        "ExpenseCategory": ExpenseCategory,
        "RecurringExpense": RecurringExpense,
        "Client": Client,
        "Sale": Sale,
        "SaleItem": SaleItem,
        "SalePayment": SalePayment,
        "ClientCollection": ClientCollection,
        "VendorCollection": VendorCollection,
        "Purchase": Purchase,
        "PurchaseItem": PurchaseItem,
        "PurchasePayment": PurchasePayment,
        "BottleType": BottleType,
        "Product": Product,
        "ProductBatch": ProductBatch,
        "ProductWastage": ProductWastage,
        "Employee": Employee,
        "Expense": Expense,
        "CreditCardExpense": CreditCardExpense,
        "Loan": Loan,
        "LoanRepayment": LoanRepayment,
        "Location": Location,
        "Lead": Lead,
        "get_vendor_dues": get_vendor_dues,
        "get_sales_outstanding": get_sales_outstanding,
        "sale_item_actual_kg": sale_item_actual_kg,
        "get_cc_cycle_start_day": get_cc_cycle_start_day,
        "compute_cc_billing_month": compute_cc_billing_month,
        "get_cc_cycle_range": get_cc_cycle_range,
    }))

    return app


# -----------------------------------------------------------------------------
# Models
# -----------------------------------------------------------------------------
class AppSetting(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), unique=True, nullable=False)
    value = db.Column(db.String(255), nullable=True)

class CashLedger(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False)
    transaction_type = db.Column(db.String(16), nullable=False) # 'Received' or 'Used'
    client_name = db.Column(db.String(160), nullable=True) 
    category = db.Column(db.String(160), nullable=True)
    employee_id = db.Column(db.Integer, db.ForeignKey('employee.id'), nullable=True)
    employee = db.relationship("Employee", backref="cash_ledgers")
    amount = db.Column(db.Float, nullable=False)
    notes = db.Column(db.Text, nullable=True)
    expense_id = db.Column(db.Integer, db.ForeignKey('expense.id'), nullable=True)
    expense = db.relationship("Expense", backref="cash_ledger_source")

class ExpenseCategory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, unique=True)

class RecurringExpense(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    amount = db.Column(db.Float, nullable=False)

class Client(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False, unique=True)
    address = db.Column(db.Text, nullable=True)
    gst = db.Column(db.String(32), nullable=True)
    phone = db.Column(db.String(20), nullable=True)
    opening_balance = db.Column(db.Float, nullable=False, default=0.0)
    is_client = db.Column(db.Boolean, default=True, nullable=False, server_default='1')
    is_vendor = db.Column(db.Boolean, default=False, nullable=False, server_default='0')
    is_other = db.Column(db.Boolean, default=False, nullable=False, server_default='0')
    is_active = db.Column(db.Boolean, default=True, nullable=False, server_default='1')
    is_black = db.Column(db.Boolean, default=False, nullable=False, server_default='0')
    custom_order_cycle_days = db.Column(db.Integer, nullable=True)
    followup_snooze_until = db.Column(db.Date, nullable=True)
    followup_muted = db.Column(db.Boolean, default=False, nullable=False, server_default="0")
    state = db.Column(db.String(80), nullable=True)
    state_code = db.Column(db.String(10), nullable=True)
    shipping_address = db.Column(db.Text, nullable=True)
    shipping_state = db.Column(db.String(80), nullable=True)
    shipping_state_code = db.Column(db.String(10), nullable=True)

    def __repr__(self) -> str:
        return f"<Client {self.name}>"


class Sale(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False)
    client_name = db.Column(db.String(160), nullable=False)
    freight = db.Column(db.Float, nullable=False, default=0.0)
    quantity_kg = db.Column(db.Float, nullable=False, default=0.0, server_default="0.0")
    sale_type = db.Column(db.String(16), nullable=False, default="bill")
    is_black = db.Column(db.Boolean, default=False, nullable=False, server_default='0')

    gst_percent = db.Column(db.Float, nullable=False, default=0.0)

    subtotal = db.Column(db.Float, nullable=False, default=0.0)
    cgst_amount = db.Column(db.Float, nullable=False, default=0.0)
    sgst_amount = db.Column(db.Float, nullable=False, default=0.0)
    igst_amount = db.Column(db.Float, nullable=False, default=0.0)

    misc_amount = db.Column(db.Float, nullable=False, default=0.0)

    grand_total = db.Column(db.Float, nullable=False, default=0.0)

    items = db.relationship("SaleItem", backref="sale", cascade="all, delete-orphan")
    payments = db.relationship("SalePayment", backref="sale_ref", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<Sale {self.id} {self.date} {self.client_name}>"

    @property
    def total_qty(self) -> float:
        return sum((i.quantity_kg or 0.0) for i in self.items)

    def total_cp(self) -> float:
        # User requested raw cost price (cost/kg * quantity)
        total = sum((i.cost_rate_per_kg or 0.0) * (i.quantity_kg or 0.0) for i in self.items)
        return round(total, 2)

    def total_sp(self) -> float:
        total = sum((i.selling_rate_per_kg or 0.0) * (i.quantity_kg or 0.0) for i in self.items)
        return round(total, 2)

    # alias for reports and payments
    def total_amount(self):
        if self.grand_total and self.grand_total > 0:
            return round(self.grand_total, 2)
        return self.total_sp()

    def pl(self) -> float:
        # P/L = Selling Subtotal - (Raw Cost + Freight + Misc)
        # Note: Tax is matching so it cancels out for net P/L if items are inclusive/exclusive
        # but user specifically asked for SP - (total CP + freight + msc)
        raw_cp = self.total_cp()
        return round(self.total_sp() - (raw_cp + (self.freight or 0.0) + (self.misc_amount or 0.0)), 2)

    def total_received(self):
        return round(sum(p.amount for p in self.payments), 2)

    def balance_due(self):
        return round(self.total_amount() - self.total_received(), 2)

    def payment_status(self):
        if self.total_received() == 0:
            return "Unpaid"
        elif self.balance_due() > 0:
            return "Partial"
        else:
            return "Paid"

class Employee(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    monthly_salary = db.Column(db.Float, nullable=False, default=0.0)

class Expense(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    employee_id = db.Column(db.Integer, db.ForeignKey('employee.id'), nullable=True)
    employee = db.relationship("Employee", backref="expenses")
    loan_id = db.Column(db.Integer, db.ForeignKey('loan.id'), nullable=True)

    date = db.Column(db.Date, nullable=False)

    category = db.Column(db.String(120), nullable=False)
    description = db.Column(db.String(300))

    amount = db.Column(db.Float, nullable=False)

    mode = db.Column(db.String(50))   # Cash / Bank / UPI
    is_given = db.Column(db.Boolean, default=False, nullable=False, server_default='0')

    created_at = db.Column(
        db.DateTime,
        default=datetime.utcnow
    )

    def __repr__(self):
        return f"<Expense {self.category} ₹{self.amount}>"


class CreditCardExpense(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    card_bank = db.Column(db.String(50), nullable=False)
    card_last4 = db.Column(db.String(10), nullable=False)
    amount = db.Column(db.Float, nullable=False)
    merchant = db.Column(db.String(200))
    txn_date = db.Column(db.Date, nullable=False)
    category = db.Column(db.String(120), nullable=False, default="Uncategorized")
    reference_no = db.Column(db.String(100), nullable=True)
    billing_month = db.Column(db.String(7), nullable=False) # YYYY-MM
    status = db.Column(db.String(20), default="unbilled") # unbilled / billed / paid
    is_emi = db.Column(db.Boolean, default=False)
    notes = db.Column(db.String(500))
    raw_sms = db.Column(db.Text)
    source = db.Column(db.String(20), default="sms") # sms / manual
    expense_id = db.Column(db.Integer, db.ForeignKey('expense.id'), nullable=True)
    expense = db.relationship("Expense", backref="credit_card_source")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<CCExpense {self.card_bank} {self.card_last4} ₹{self.amount}>"


class SmsIngestLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    raw_sms = db.Column(db.Text, nullable=False, unique=True)
    sender = db.Column(db.String(50))
    received_at = db.Column(db.DateTime, default=datetime.utcnow)
    target_table = db.Column(db.String(50)) # 'expense' or 'credit_card' or 'bank_transaction' or 'ignored'
    target_id = db.Column(db.Integer)

    def __repr__(self):
        return f"<SmsIngestLog {self.id}>"


class BankTransaction(db.Model):
    """Dedicated Bank Credit & Debit transaction ledger (populated via Android SMS or manual entry)."""
    id = db.Column(db.Integer, primary_key=True)
    txn_date = db.Column(db.Date, nullable=False)
    txn_type = db.Column(db.String(16), nullable=False)  # 'Credit' or 'Debit'
    amount = db.Column(db.Float, nullable=False, default=0.0)
    account_last4 = db.Column(db.String(16), nullable=True)
    bank_name = db.Column(db.String(100), nullable=True)
    party_info = db.Column(db.String(255), nullable=True)
    reference_no = db.Column(db.String(120), nullable=True)
    avl_balance = db.Column(db.Float, nullable=True)
    notes = db.Column(db.String(500), nullable=True)
    raw_sms = db.Column(db.Text, nullable=True)
    source = db.Column(db.String(20), nullable=False, default="sms")  # 'sms' or 'manual'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self):
        return f"<BankTransaction {self.txn_type} ₹{self.amount} {self.txn_date}>"


class SaleItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sale.id"), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=True)
    bottle_type_id = db.Column(db.Integer, db.ForeignKey("bottle_type.id"), nullable=True) 
    quantity_kg = db.Column(db.Float, nullable=False, default=0.0)  # for bottles = num_batches
    cost_rate_per_kg = db.Column(db.Float, nullable=False, default=0.0)
    selling_rate_per_kg = db.Column(db.Float, nullable=True, default=0.0)
    gst_percent = db.Column(db.Float, nullable=False, default=0.0, server_default="0.0")
    product = db.relationship("Product", foreign_keys=[product_id], lazy="joined")
    bottle_type = db.relationship("BottleType", foreign_keys=[bottle_type_id], lazy="joined")

    def __repr__(self) -> str:
        prod_info = f" product={self.product_id}" if self.product_id else ""
        return f"<SaleItem {self.quantity_kg}kg cost={self.cost_rate_per_kg} sp={self.selling_rate_per_kg}{prod_info}>"


class SalePayment(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    sale_id = db.Column(
        db.Integer,
        db.ForeignKey("sale.id"),
        nullable=False
    )

    date = db.Column(db.Date, nullable=False)
    amount = db.Column(db.Float, nullable=False)

    mode = db.Column(db.String(50))   # Cash / Bank / UPI
    notes = db.Column(db.String(250))

    collection_id = db.Column(
        db.Integer,
        db.ForeignKey("client_collection.id"),
        nullable=True
    )

class ClientCollection(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), nullable=False)
    date = db.Column(db.Date, nullable=False)
    amount = db.Column(db.Float, nullable=False)
    mode = db.Column(db.String(50))   # Cash / Bank / UPI
    notes = db.Column(db.String(250))

    client = db.relationship("Client", backref=db.backref("collections", cascade="all, delete-orphan"))
    payments = db.relationship("SalePayment", backref="collection_ref", cascade="all, delete-orphan")


class VendorCollection(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    vendor_name = db.Column(db.String(160), nullable=False)
    date = db.Column(db.Date, nullable=False)
    amount = db.Column(db.Float, nullable=False)
    mode = db.Column(db.String(50))   # Cash / Bank / UPI
    notes = db.Column(db.String(250))

    payments = db.relationship("PurchasePayment", backref="vendor_collection_ref", cascade="all, delete-orphan")


class Purchase(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False)
    vendor_name = db.Column(db.String(160), nullable=False)
    freight = db.Column(db.Float, nullable=False, default=0.0)

    gst_percent = db.Column(db.Float, nullable=False, default=0.0)
    subtotal = db.Column(db.Float, nullable=False, default=0.0)
    cgst_amount = db.Column(db.Float, nullable=False, default=0.0)
    sgst_amount = db.Column(db.Float, nullable=False, default=0.0)
    igst_amount = db.Column(db.Float, nullable=False, default=0.0)
    grand_total = db.Column(db.Float, nullable=False, default=0.0)

    items = db.relationship("PurchaseItem", backref="purchase", cascade="all, delete-orphan")
    payments = db.relationship("PurchasePayment", backref="purchase_ref", cascade="all, delete-orphan")

    def total_cost(self):
        # If GST-based total exists, use it
        if self.grand_total and self.grand_total > 0:
            return round(self.grand_total, 2)

        # Fallback for old purchases
        total = sum(
            (i.rate_per_kg or 0.0) * (i.quantity_kg or 0.0)
            for i in self.items
        )
        total += (self.freight or 0.0)

        return round(total, 2)
    
    def total_quantity(self):
        return round(sum(i.quantity_kg or 0 for i in self.items), 2)

    def avg_cost_per_kg(self):
        qty = self.total_quantity()
        if qty == 0:
            return 0
        return round(self.total_cost() / qty, 2)
    
    def avg_raw_rate_per_kg(self):
        total_qty = sum(i.quantity_kg or 0 for i in self.items)
        if total_qty == 0:
            return 0
        total_value = sum(
            (i.rate_per_kg or 0) * (i.quantity_kg or 0)
            for i in self.items
        )
        return round(total_value / total_qty, 2)

    def total_paid(self):
        return round(sum(p.amount for p in self.payments), 2)

    def balance_due(self):
        return round(self.total_cost() - self.total_paid(), 2)

    def payment_status(self):
        if self.total_paid() == 0:
            return "Unpaid"
        elif self.balance_due() > 0:
            return "Partial"
        else:
            return "Paid"



class PurchaseItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    purchase_id = db.Column(db.Integer, db.ForeignKey("purchase.id"), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=True)

    quantity_kg = db.Column(db.Float, nullable=False, default=0.0)
    rate_per_kg = db.Column(db.Float, nullable=False, default=0.0)


class PurchasePayment(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    purchase_id = db.Column(
        db.Integer,
        db.ForeignKey("purchase.id"),
        nullable=False
    )

    date = db.Column(db.Date, nullable=False)
    amount = db.Column(db.Float, nullable=False)

    mode = db.Column(db.String(50))   # Cash / Bank / UPI
    notes = db.Column(db.String(250))

    collection_id = db.Column(
        db.Integer,
        db.ForeignKey("vendor_collection.id"),
        nullable=True
    )




class BottleType(db.Model):
    __tablename__ = "bottle_type"

    id = db.Column(db.Integer, primary_key=True)
    label = db.Column(db.String(64), nullable=False, unique=True)
    quantity_ltr = db.Column(db.Float, nullable=False, default=0.0)
    bottles_in_batch = db.Column(db.Integer, nullable=False, default=1)
    can_price = db.Column(db.Float, nullable=False, default=0.0)
    price_per_kg = db.Column(db.Float, nullable=False, default=0.0)
    box_cost = db.Column(db.Float, nullable=False, default=0.0)
    selling_price_per_batch = db.Column(db.Float, nullable=False, default=0.0)

    def __repr__(self) -> str:
        return f"<BottleType {self.label} x{self.bottles_in_batch}>"

    def cp_per_batch(self) -> float:
        bottle_cost = (self.can_price or 0.0) * (self.bottles_in_batch or 0)
        chemical_cost = (self.price_per_kg or 0.0) * (self.quantity_ltr or 0.0) * (self.bottles_in_batch or 0)
        return round(bottle_cost + chemical_cost + (self.box_cost or 0.0), 2)

    def sp_per_batch(self) -> float:
        return round(self.selling_price_per_batch or 0.0, 2)


class Product(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False, unique=True)
    current_stock_kg = db.Column(db.Float, nullable=False, default=0.0)
    white_stock_kg = db.Column(db.Float, nullable=False, default=0.0, server_default="0.0")
    min_stock_kg = db.Column(db.Float, nullable=False, default=0.0)
    valuation_rate = db.Column(db.Float, nullable=False, default=0.0)
    hsn_code = db.Column(db.String(32), nullable=True)
    gst_rate = db.Column(db.Float, nullable=False, default=18.0, server_default="18.0")
    
    def change_stock(self, amount):
        self.current_stock_kg = round((self.current_stock_kg or 0.0) + amount, 2)

    def change_white_stock(self, amount):
        self.white_stock_kg = round((self.white_stock_kg or 0.0) + amount, 2)

    def __repr__(self) -> str:
        return f"<Product {self.name} {self.current_stock_kg}kg>"

class ProductBatch(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=False)
    rate = db.Column(db.Float, nullable=False, default=0.0)
    quantity_kg = db.Column(db.Float, nullable=False, default=0.0)

    product = db.relationship("Product", backref=db.backref("batches", cascade="all, delete-orphan"))

    def __repr__(self) -> str:
        return f"<ProductBatch product={self.product_id} rate={self.rate} qty={self.quantity_kg}>"

class QuickSaleEntry(db.Model):
    """Report-only entries from the White vs Black popup. Never touches stock, sales or ledgers."""
    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=False)
    client_name = db.Column(db.String(160), nullable=False)
    quantity_kg = db.Column(db.Float, nullable=False, default=0.0)
    is_black = db.Column(db.Boolean, default=False, nullable=False, server_default='0')
    direction = db.Column(db.String(10), nullable=False, default="reduce", server_default="reduce")  # reduce / add
    note = db.Column(db.String(300), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    product = db.relationship("Product", foreign_keys=[product_id], lazy="joined")

    @property
    def is_add(self) -> bool:
        return (self.direction or "reduce") == "add"

    @property
    def display_note(self) -> str:
        return self.note or self.client_name or ""


class TaxInvoice(db.Model):
    """Independent GST Tax Invoice (Tally-style). Never touches stock, sales, or ledgers."""
    id = db.Column(db.Integer, primary_key=True)
    invoice_no = db.Column(db.String(64), nullable=False, unique=True)
    invoice_date = db.Column(db.Date, nullable=False)
    eway_bill_no = db.Column(db.String(64), nullable=True)
    delivery_note = db.Column(db.String(120), nullable=True)
    mode_terms_payment = db.Column(db.String(120), nullable=True)
    reference_no_date = db.Column(db.String(120), nullable=True)
    other_references = db.Column(db.String(120), nullable=True)
    buyers_order_no = db.Column(db.String(120), nullable=True)
    buyers_order_date = db.Column(db.String(64), nullable=True)
    dispatch_doc_no = db.Column(db.String(120), nullable=True)
    delivery_note_date = db.Column(db.String(64), nullable=True)
    dispatched_through = db.Column(db.String(160), nullable=True)
    destination = db.Column(db.String(160), nullable=True)
    lr_rr_no = db.Column(db.String(160), nullable=True)
    motor_vehicle_no = db.Column(db.String(64), nullable=True)
    terms_of_delivery = db.Column(db.Text, nullable=True)

    consignee_name = db.Column(db.String(200), nullable=False, default="")
    consignee_address = db.Column(db.Text, nullable=True)
    consignee_gstin = db.Column(db.String(32), nullable=True)
    consignee_state = db.Column(db.String(80), nullable=True)
    consignee_state_code = db.Column(db.String(10), nullable=True)

    buyer_name = db.Column(db.String(200), nullable=False, default="")
    buyer_address = db.Column(db.Text, nullable=True)
    buyer_gstin = db.Column(db.String(32), nullable=True)
    buyer_state = db.Column(db.String(80), nullable=True)
    buyer_state_code = db.Column(db.String(10), nullable=True)
    place_of_supply = db.Column(db.String(80), nullable=True)

    tax_type = db.Column(db.String(16), nullable=False, default="cgst_sgst")  # cgst_sgst or igst
    cgst_rate = db.Column(db.Float, nullable=False, default=9.0)
    sgst_rate = db.Column(db.Float, nullable=False, default=9.0)
    igst_rate = db.Column(db.Float, nullable=False, default=18.0)

    subtotal = db.Column(db.Float, nullable=False, default=0.0)
    cgst_amount = db.Column(db.Float, nullable=False, default=0.0)
    sgst_amount = db.Column(db.Float, nullable=False, default=0.0)
    igst_amount = db.Column(db.Float, nullable=False, default=0.0)
    round_off = db.Column(db.Float, nullable=False, default=0.0)
    grand_total = db.Column(db.Float, nullable=False, default=0.0)
    total_qty = db.Column(db.Float, nullable=False, default=0.0)
    linked_sale_id = db.Column(db.Integer, nullable=True)
    is_cancelled = db.Column(db.Boolean, default=False, nullable=False, server_default="0")
    cancel_reason = db.Column(db.String(300), nullable=True)

    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    items = db.relationship("TaxInvoiceItem", backref="invoice", cascade="all, delete-orphan")


class TaxInvoiceItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey("tax_invoice.id"), nullable=False)
    description = db.Column(db.String(240), nullable=False)
    hsn_sac = db.Column(db.String(32), nullable=True)
    quantity = db.Column(db.Float, nullable=False, default=0.0)
    rate = db.Column(db.Float, nullable=False, default=0.0)
    unit = db.Column(db.String(16), nullable=False, default="KGS")
    amount = db.Column(db.Float, nullable=False, default=0.0)
    cost_rate = db.Column(db.Float, nullable=True)  # Selected batch cost rate (Admin-only, used when copying to Sale)


class CashMemo(db.Model):
    """Independent Cash Memo (Admin-only, never touches stock or ledgers)."""
    id = db.Column(db.Integer, primary_key=True)
    memo_no = db.Column(db.String(64), nullable=True)
    memo_date = db.Column(db.Date, nullable=False)
    customer_name = db.Column(db.String(200), nullable=False, default="")
    company_name = db.Column(db.String(160), nullable=False, default="MAYA CHEMICALS")
    mobile = db.Column(db.String(40), nullable=True, default="8506807392")
    grand_total = db.Column(db.Float, nullable=False, default=0.0)
    linked_sale_id = db.Column(db.Integer, nullable=True)
    is_settled = db.Column(db.Boolean, default=False, nullable=False, server_default='0')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    items = db.relationship("CashMemoItem", backref="memo", cascade="all, delete-orphan")


class CashMemoItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    memo_id = db.Column(db.Integer, db.ForeignKey("cash_memo.id"), nullable=False)
    item_date = db.Column(db.Date, nullable=True)
    sale_id = db.Column(db.Integer, nullable=True)
    particulars = db.Column(db.String(240), nullable=False)
    quantity = db.Column(db.Float, nullable=False, default=0.0)
    rate = db.Column(db.Float, nullable=False, default=0.0)
    amount = db.Column(db.Float, nullable=False, default=0.0)


class Challan(db.Model):
    """Independent Challan (Admin-only, no link to sales, stock, or ledgers)."""
    id = db.Column(db.Integer, primary_key=True)
    challan_no = db.Column(db.String(64), nullable=True)
    challan_date = db.Column(db.Date, nullable=False)
    customer_name = db.Column(db.String(200), nullable=False, default="")
    vehicle_no = db.Column(db.String(64), nullable=True, default="")
    company_name = db.Column(db.String(160), nullable=False, default="MAYA CHEMICALS")
    mobile = db.Column(db.String(40), nullable=True, default="8506807392")
    grand_total = db.Column(db.Float, nullable=False, default=0.0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    items = db.relationship("ChallanItem", backref="challan", cascade="all, delete-orphan")


class ChallanItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    challan_id = db.Column(db.Integer, db.ForeignKey("challan.id"), nullable=False)
    particulars = db.Column(db.String(240), nullable=False)
    quantity = db.Column(db.Float, nullable=False, default=0.0)
    rate = db.Column(db.Float, nullable=False, default=0.0)
    amount = db.Column(db.Float, nullable=False, default=0.0)


class PurchaseBill(db.Model):
    """Supplier purchase bill PDF/photo shared with CA inside /invoices/purchases."""
    id = db.Column(db.Integer, primary_key=True)
    bill_date = db.Column(db.Date, nullable=False)
    vendor_name = db.Column(db.String(200), nullable=False)
    invoice_no = db.Column(db.String(80), nullable=True)
    grand_total = db.Column(db.Float, nullable=False, default=0.0)
    filename = db.Column(db.String(255), nullable=False)
    original_name = db.Column(db.String(255), nullable=True)
    notes = db.Column(db.String(300), nullable=True)
    linked_purchase_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class ProductWastage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=False)
    date = db.Column(db.Date, nullable=False)
    quantity_kg = db.Column(db.Float, nullable=False, default=0.0)
    rate_per_kg = db.Column(db.Float, nullable=False, default=0.0)
    notes = db.Column(db.String(250), nullable=True)

    product = db.relationship("Product", backref=db.backref("wastages", cascade="all, delete-orphan"))

    def __repr__(self) -> str:
        return f"<ProductWastage product={self.product_id} date={self.date} qty={self.quantity_kg}kg>"

def adjust_batch_stock(product_id, rate, amount):
    """
    Adjusts the stock of a specific product batch (rate-based).
    If the batch doesn't exist, it creates a new one.
    """
    rate = round(float(rate or 0.0), 4)
    batch = ProductBatch.query.filter_by(product_id=product_id, rate=rate).first()
    if not batch:
        batch = ProductBatch(product_id=product_id, rate=rate, quantity_kg=0.0)
        db.session.add(batch)
    batch.quantity_kg = round((batch.quantity_kg or 0.0) + amount, 2)

def sync_product_total_stock(product_id):
    """
    Synchronizes a product's current_stock_kg to be the sum of all its batches.
    """
    prod = Product.query.get(product_id)
    if prod:
        total_stock = sum(b.quantity_kg for b in prod.batches)
        prod.current_stock_kg = round(total_stock, 2)

class Location(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, unique=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    def __repr__(self) -> str:
        return f"<Location {self.name}>"


class Lead(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    location_id = db.Column(db.Integer, db.ForeignKey("location.id"), nullable=True)
    indiamart_link = db.Column(db.String(1024), nullable=True)
    deal_status = db.Column(db.String(64), nullable=True)
    comments = db.Column(db.Text, nullable=True)
    address = db.Column(db.String(1024), nullable=True)           # <-- NEW
    google_maps_link = db.Column(db.String(1024), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    location = db.relationship("Location", backref=db.backref("leads", cascade="all, delete-orphan"))

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "location_id": self.location_id,
            "location_name": self.location.name if self.location else None,
            "indiamart_link": self.indiamart_link,
            "deal_status": self.deal_status,
            "comments": self.comments,
            "address": self.address,
            "google_maps_link": self.google_maps_link,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }

    def __repr__(self) -> str:
        return f"<Lead {self.name} @ {self.location_id}>"


class Loan(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    loan_name = db.Column(db.String(200), nullable=True)
    loan_type = db.Column(db.String(16), nullable=False)          # "given" or "taken"
    party_name = db.Column(db.String(200), nullable=False)
    principal = db.Column(db.Float, nullable=False, default=0.0)
    interest_rate = db.Column(db.Float, nullable=False, default=0.0)   # % per year
    date_issued = db.Column(db.Date, nullable=False)
    due_date = db.Column(db.Date, nullable=True)
    notes = db.Column(db.Text, nullable=True)
    is_closed = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    payment_frequency = db.Column(db.String(20), nullable=False, default="one_time") # "monthly" or "one_time"
    total_emi = db.Column(db.Integer, nullable=True, default=0)

    repayments = db.relationship("LoanRepayment", backref="loan", cascade="all, delete-orphan", order_by="LoanRepayment.date")

    def emis_paid(self):
        return len(self.repayments)

    def emis_left(self):
        return max(0, (self.total_emi or 0) - self.emis_paid())

    def emi_amount(self):
        if self.payment_frequency == 'monthly' and self.total_emi and self.total_emi > 0:
            return round(self.total_due() / self.total_emi, 2)
        return 0.0

    def total_repaid(self):
        return round(sum(r.amount for r in self.repayments), 2)

    def interest_accrued(self):
        """Simple interest accrued from issue date to today (or due_date if closed)."""
        if not self.interest_rate or self.interest_rate == 0:
            return 0.0
        from datetime import date as date_cls
        end = self.due_date if (self.is_closed and self.due_date) else date_cls.today()
        days = (end - self.date_issued).days
        if days <= 0:
            return 0.0
        return round(self.principal * (self.interest_rate / 100) * days / 365, 2)

    def total_due(self):
        return round(self.principal + self.interest_accrued(), 2)

    def outstanding(self):
        return round(self.total_due() - self.total_repaid(), 2)

    def status(self):
        if self.is_closed:
            return "Closed"
        from datetime import date as date_cls
        if self.due_date and date_cls.today() > self.due_date:
            return "Overdue"
        return "Active"

    def __repr__(self):
        return f"<Loan {self.loan_type} {self.party_name} ₹{self.principal}>"


class LoanRepayment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    loan_id = db.Column(db.Integer, db.ForeignKey("loan.id"), nullable=False)
    date = db.Column(db.Date, nullable=False)
    amount = db.Column(db.Float, nullable=False)
    mode = db.Column(db.String(50), nullable=True)     # Cash / Bank / UPI
    notes = db.Column(db.String(250), nullable=True)

    def __repr__(self):
        return f"<LoanRepayment loan={self.loan_id} ₹{self.amount}>"



# -----------------------------------------------------------------------------
# Small helpers
# -----------------------------------------------------------------------------

def sale_item_actual_kg(item: SaleItem) -> float:
    """
    Returns actual KG for a sale item.
    - Bill items: quantity_kg is already KG
    - Bottle (cash) items: quantity_kg = batches
    """
    if not item:
        return 0.0

    # Bottle sale
    if item.bottle_type_id:
        bt = BottleType.query.get(item.bottle_type_id)
        if not bt:
            return 0.0
        return (
            (bt.quantity_ltr or 0.0)
            * (bt.bottles_in_batch or 0)
            * (item.quantity_kg or 0.0)
        )

    # Bill sale
    return item.quantity_kg or 0.0



def _to_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _to_int(value, default: int = 0) -> int:
    try:
        return int(float(value))
    except Exception:
        return default


def _parse_date(date_str: str) -> datetime.date:
    return datetime.strptime(date_str, "%Y-%m-%d").date()


def to_kg(quantity: float, unit: str) -> float:
    q = _to_float(quantity, 0.0)
    if (unit or "").strip().lower() == "ton":
        return q * KG_PER_TON
    return q


def commit_or_rollback():
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def _get_app_setting(key: str, default: str = "") -> str:
    setting = AppSetting.query.filter_by(key=key).first()
    return setting.value if (setting and setting.value is not None) else default


def _set_app_setting(key: str, value: str) -> None:
    setting = AppSetting.query.filter_by(key=key).first()
    if not setting:
        setting = AppSetting(key=key, value=value)
        db.session.add(setting)
    else:
        setting.value = value


def paginate_items(items, default_per_page: int = 25):
    """Slice a list for the current ?page= & ?per_page= query params."""
    import math
    total = len(items)
    per_page = _to_int(request.args.get("per_page"), default_per_page)
    if per_page not in (25, 50, 100):
        per_page = default_per_page
    total_pages = max(1, math.ceil(total / per_page)) if total > 0 else 1
    page = _to_int(request.args.get("page"), 1)
    page = max(1, min(page, total_pages))
    start = (page - 1) * per_page
    end = start + per_page
    page_items = items[start:end]

    # Compact page window: [1, None, p-1, p, p+1, None, total_pages]
    if total_pages <= 7:
        pages = list(range(1, total_pages + 1))
    else:
        pages = [1]
        if page > 3:
            pages.append(None)
        for p in range(max(2, page - 1), min(total_pages - 1, page + 1) + 1):
            pages.append(p)
        if page < total_pages - 2:
            pages.append(None)
        pages.append(total_pages)

    pagination = {
        "page": page,
        "per_page": per_page,
        "total": total,
        "total_pages": total_pages,
        "start_idx": start + 1 if total > 0 else 0,
        "end_idx": min(end, total),
        "has_prev": page > 1,
        "has_next": page < total_pages,
        "pages": pages,
    }
    return page_items, pagination


def format_indian_number(value, decimals: int = 2) -> str:
    """Format number with Indian commas: 327483.0 -> '3,27,483.00'."""
    try:
        num = float(value or 0.0)
    except Exception:
        num = 0.0
    neg = num < 0
    num = abs(num)
    s = f"{num:.{decimals}f}"
    int_part, dot, dec_part = s.partition(".")
    if len(int_part) > 3:
        last3 = int_part[-3:]
        rest = int_part[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        groups.reverse()
        int_part = ",".join(groups) + "," + last3
    out = f"{int_part}{dot}{dec_part}" if decimals > 0 else int_part
    return f"-{out}" if neg else out


def amount_to_indian_words(amount) -> str:
    """Convert numeric INR amount to Tally-style Indian words: 'INR Three Lakh ... Only'."""
    ones = [
        "", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine",
        "Ten", "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen",
        "Seventeen", "Eighteen", "Nineteen",
    ]
    tens = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]

    def _two(n: int) -> str:
        if n < 20:
            return ones[n]
        return (tens[n // 10] + (" " + ones[n % 10] if n % 10 else "")).strip()

    def _convert(n: int) -> str:
        if n == 0:
            return "Zero"
        parts = []
        crore, n = divmod(n, 10000000)
        if crore:
            parts.append(f"{_convert(crore)} Crore")
        lakh, n = divmod(n, 100000)
        if lakh:
            parts.append(f"{_two(lakh)} Lakh")
        thousand, n = divmod(n, 1000)
        if thousand:
            parts.append(f"{_two(thousand)} Thousand")
        hundred, n = divmod(n, 100)
        if hundred:
            parts.append(f"{ones[hundred]} Hundred")
        if n:
            parts.append(_two(n))
        return " ".join(parts)

    try:
        val = round(abs(float(amount or 0.0)), 2)
    except Exception:
        val = 0.0
    rupees = int(val)
    paise = int(round((val - rupees) * 100))
    if paise == 100:
        rupees += 1
        paise = 0
    words = f"INR {_convert(rupees)}"
    if paise > 0:
        words += f" and {_two(paise)} Paise"
    return f"{words} Only"


INDIAN_STATES = [
    ("01", "Jammu and Kashmir"), ("02", "Himachal Pradesh"), ("03", "Punjab"),
    ("04", "Chandigarh"), ("05", "Uttarakhand"), ("06", "Haryana"),
    ("07", "Delhi"), ("08", "Rajasthan"), ("09", "Uttar Pradesh"),
    ("10", "Bihar"), ("11", "Sikkim"), ("12", "Arunachal Pradesh"),
    ("13", "Nagaland"), ("14", "Manipur"), ("15", "Mizoram"),
    ("16", "Tripura"), ("17", "Meghalaya"), ("18", "Assam"),
    ("19", "West Bengal"), ("20", "Jharkhand"), ("21", "Odisha"),
    ("22", "Chhattisgarh"), ("23", "Madhya Pradesh"), ("24", "Gujarat"),
    ("26", "Dadra and Nagar Haveli and Daman and Diu"), ("27", "Maharashtra"),
    ("29", "Karnataka"), ("30", "Goa"), ("31", "Lakshadweep"),
    ("32", "Kerala"), ("33", "Tamil Nadu"), ("34", "Puducherry"),
    ("35", "Andaman and Nicobar Islands"), ("36", "Telangana"),
    ("37", "Andhra Pradesh"), ("38", "Ladakh"),
]
INDIAN_STATE_CODE_MAP = {name.lower(): code for code, name in INDIAN_STATES}


DEFAULT_INVOICE_PROFILE = {
    "company_name": "MAYA CHEM",
    "address": "",
    "gstin": "",
    "state_name": "Uttar Pradesh",
    "state_code": "09",
    "contact": "",
    "bank_holder": "",
    "bank_name": "",
    "bank_account": "",
    "bank_branch_ifsc": "",
    "default_vehicle_no": "",
    "declaration": "We declare that this invoice shows the actual price of the goods described and that all particulars are true and correct.",
}


def _get_invoice_profile() -> dict:
    import json as _json
    raw = _get_app_setting("invoice_seller_profile", "")
    profile = dict(DEFAULT_INVOICE_PROFILE)
    if raw:
        try:
            profile.update(_json.loads(raw))
        except Exception:
            pass
    return profile


def _save_invoice_profile(data: dict) -> None:
    import json as _json
    _set_app_setting("invoice_seller_profile", _json.dumps(data))


def _suggest_next_invoice_no(inv_date: date) -> str:
    """Suggest Indian FY invoice number like 2026-27/01."""
    fy_start = inv_date.year if inv_date.month >= 4 else inv_date.year - 1
    prefix = f"{fy_start}-{str(fy_start + 1)[-2:]}/"
    existing = TaxInvoice.query.filter(TaxInvoice.invoice_no.like(f"{prefix}%")).all()
    max_seq = 0
    for inv in existing:
        tail = inv.invoice_no[len(prefix):]
        if tail.isdigit():
            max_seq = max(max_seq, int(tail))
    return f"{prefix}{max_seq + 1:02d}"


def compute_party_trends():
    """Return (active_trends, dormant_trends) using recent median order cycle or custom override."""
    import statistics

    clients = Client.query.filter_by(is_active=True, is_client=True).all()
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    active_trends = []
    dormant_trends = []

    for client in clients:
        if client.followup_muted:
            continue
        sales = Sale.query.filter_by(client_name=client.name).order_by(Sale.date.asc()).all()
        if not sales:
            continue

        custom_cycle = client.custom_order_cycle_days if (client.custom_order_cycle_days and client.custom_order_cycle_days > 0) else None
        if custom_cycle is not None:
            cycle_days = float(custom_cycle)
        else:
            if len(sales) < 2:
                continue
            # Use distinct order dates so multiple bills on the same day don't create 0-day gaps
            order_dates = sorted({s.date for s in sales})
            if len(order_dates) < 2:
                continue
            intervals = [(order_dates[i] - order_dates[i - 1]).days for i in range(1, len(order_dates))]
            recent_intervals = intervals[-6:]
            cycle_days = float(statistics.median(recent_intervals))

        last_sale_date = sales[-1].date
        expected_date = last_sale_date + timedelta(days=max(1, round(cycle_days)))
        days_until = (expected_date - today).days

        is_snoozed = bool(client.followup_snooze_until and client.followup_snooze_until > today)
        dormant_cutoff = max(cycle_days * 3, 90)
        is_dormant = (days_until < 0) and (abs(days_until) > dormant_cutoff) and (custom_cycle is None)

        if is_dormant:
            status = "Dormant"
        elif days_until < 0:
            status = "Overdue"
        elif days_until <= 3:
            status = "Due Soon"
        else:
            status = "Normal"

        phone_digits = "".join(ch for ch in (client.phone or "") if ch.isdigit())
        if len(phone_digits) == 10:
            phone_digits = "91" + phone_digits

        row = {
            "client_id": client.id,
            "client_name": client.name,
            "phone": client.phone or "",
            "wa_phone": phone_digits,
            "total_orders": len(sales),
            "avg_cycle": round(cycle_days, 1),
            "custom_cycle": custom_cycle,
            "last_order_date": last_sale_date,
            "expected_date": expected_date,
            "days_until": days_until,
            "status": status,
            "is_snoozed": is_snoozed,
            "snooze_until": client.followup_snooze_until,
        }
        if is_dormant:
            dormant_trends.append(row)
        else:
            active_trends.append(row)

    # Most urgent (unsnoozed, most overdue) first
    active_trends.sort(key=lambda x: (x["is_snoozed"], x["days_until"]))
    dormant_trends.sort(key=lambda x: x["last_order_date"], reverse=True)
    return active_trends, dormant_trends


def send_telegram_followup_digest(force_send: bool = False):
    """Send today's Overdue + Due Soon follow-up digest to configured Telegram chat ID(s)."""
    import urllib.request
    import urllib.parse
    import json as _json
    import html as _html

    token = _get_app_setting("telegram_bot_token", "").strip()
    chat_ids_raw = _get_app_setting("telegram_chat_id", "").strip()
    if not token or not chat_ids_raw:
        return False, "Telegram Bot Token and Chat ID are not configured yet."

    chat_ids = [c.strip() for c in chat_ids_raw.split(",") if c.strip()]
    active_trends, _ = compute_party_trends()
    overdue = [t for t in active_trends if t["status"] == "Overdue" and not t["is_snoozed"]]
    due_soon = [t for t in active_trends if t["status"] == "Due Soon" and not t["is_snoozed"]]

    if not overdue and not due_soon:
        if not force_send:
            return True, "No clients due for follow-up today (no message sent)."
        today_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y")
        text_body = f"<b>MayaChem Follow-ups ({today_str})</b>\n\nNo clients are overdue or due in the next 3 days."
    else:
        today_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y")
        lines = [f"<b>MayaChem Order Follow-ups ({today_str})</b>"]
        if overdue:
            lines.append(f"\n<b>Overdue ({len(overdue)}):</b>")
            for t in overdue:
                name = _html.escape(t["client_name"])
                phone = f" ({_html.escape(t['phone'])})" if t["phone"] else ""
                lines.append(
                    f"• <b>{name}</b>{phone} — overdue by {abs(t['days_until'])}d "
                    f"(last: {t['last_order_date'].strftime('%d %b')}, cycle: {t['avg_cycle']}d)"
                )
        if due_soon:
            lines.append(f"\n<b>Due Soon ({len(due_soon)}):</b>")
            for t in due_soon:
                name = _html.escape(t["client_name"])
                phone = f" ({_html.escape(t['phone'])})" if t["phone"] else ""
                due_lbl = "due today" if t["days_until"] == 0 else f"in {t['days_until']}d"
                lines.append(
                    f"• <b>{name}</b>{phone} — {due_lbl} "
                    f"(last: {t['last_order_date'].strftime('%d %b')}, cycle: {t['avg_cycle']}d)"
                )
        text_body = "\n".join(lines)

    sent = 0
    errors = []
    for cid in chat_ids:
        try:
            payload = urllib.parse.urlencode({
                "chat_id": cid,
                "text": text_body,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            }).encode("utf-8")
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data=payload,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                res = _json.loads(resp.read().decode("utf-8"))
                if res.get("ok"):
                    sent += 1
                else:
                    errors.append(f"{cid}: {res.get('description', 'API error')}")
        except Exception as exc:
            errors.append(f"{cid}: {exc}")

    if sent and not errors:
        return True, f"Follow-up alert sent to Telegram ({len(overdue)} overdue, {len(due_soon)} due soon)."
    if sent and errors:
        return False, f"Sent to {sent} chat(s), failed for: {'; '.join(errors)}"
    return False, f"Telegram send failed: {'; '.join(errors)}"


def get_cc_cycle_start_day() -> int:
    setting = AppSetting.query.filter_by(key="cc_billing_start_day").first()
    if setting and setting.value:
        try:
            day = int(setting.value)
            if 1 <= day <= 28:
                return day
        except Exception:
            pass
    return 17


def compute_cc_billing_month(txn_date: date, start_day: int) -> str:
    if start_day <= 1 or txn_date.day < start_day:
        return f"{txn_date.year:04d}-{txn_date.month:02d}"
    if txn_date.month == 12:
        return f"{txn_date.year + 1:04d}-01"
    return f"{txn_date.year:04d}-{txn_date.month + 1:02d}"


def get_cc_cycle_range(billing_month: str, start_day: int):
    import calendar
    yr, mo = map(int, billing_month.split("-"))
    if start_day <= 1:
        last_day = calendar.monthrange(yr, mo)[1]
        return date(yr, mo, 1), date(yr, mo, last_day)
    if mo == 1:
        prev_yr, prev_mo = yr - 1, 12
    else:
        prev_yr, prev_mo = yr, mo - 1
    return date(prev_yr, prev_mo, start_day), date(yr, mo, start_day - 1)


def get_vendor_dues():

    purchases = Purchase.query.all()
    report = {}

    for p in purchases:
        vendor = p.vendor_name

        if vendor not in report:
            report[vendor] = {
                "total_purchase": 0,
                "total_paid": 0,
                "balance": 0
            }

        report[vendor]["total_purchase"] += p.total_cost()
        report[vendor]["total_paid"] += p.total_paid()
        report[vendor]["balance"] += p.balance_due()

    return report


def get_sales_outstanding():
    clients = Client.query.filter_by(is_active=True).order_by(Client.name).all()
    report = {}

    for c in clients:
        # Sales for this client
        sales = Sale.query.filter_by(client_name=c.name).all()
        
        total_sales = sum(s.total_amount() for s in sales)
        total_received = sum(s.total_received() for s in sales)
        
        # Balance = Opening Balance + Total Sales - Total Received
        # Opening balance is positive for receivable
        balance = c.opening_balance + total_sales - total_received
        
        if balance != 0:
            report[c.name] = {
                "total_sales": total_sales,
                "total_received": total_received,
                "balance": round(balance, 2),
                "phone": c.phone,
                "opening_balance": c.opening_balance
            }

    return report

# -----------------------------------------------------------------------------
# Routes
# -----------------------------------------------------------------------------
def register_routes(app: Flask) -> None:
    # --- Simple login/session wall (single-user) ---
    LOGIN_USER = os.environ.get("APP_USER", "yash")
    LOGIN_PASS = os.environ.get("APP_PASS", None)  # REQUIRED in prod

    LOGIN_FORM = """
    {% extends 'base.html' %}
    {% block content %}
    <div class="row justify-content-center">
      <div class="col-12 col-sm-8 col-md-6 col-lg-4">
        <div class="card shadow-sm">
          <div class="card-body">
            <h4 class="mb-3">Sign in</h4>
            <form method="post">
              <div class="mb-3">
                <label class="form-label">Username</label>
                <input class="form-control" name="username" required autofocus>
              </div>
              <div class="mb-3">
                <label class="form-label">Password</label>
                <input type="password" class="form-control" name="password" required>
              </div>
              <div class="form-check mb-3">
                <input class="form-check-input" type="checkbox" name="remember" id="remember">
                <label class="form-check-label" for="remember">Stay signed in</label>
              </div>
              <button class="btn btn-primary w-100">Login</button>
            </form>
          </div>
        </div>
      </div>
    </div>
    {% endblock %}
    """

    @app.context_processor
    def _inject_pagination_helper():
        from urllib.parse import urlencode
        def page_url(page_num: int) -> str:
            pairs = []
            for k, vals in request.args.lists():
                if k == "page":
                    continue
                for v in vals:
                    pairs.append((k, v))
            pairs.append(("page", str(page_num)))
            return f"{request.path}?{urlencode(pairs)}"
        return {"page_url": page_url, "indian_states": INDIAN_STATES}

    @app.before_request
    def _require_login():
        # allow login, static, sms ingest, and bearer-token-protected MCP endpoint without session cookie
        open_endpoints = {"login", "invoices_login", "logout", "static", "api_sms_ingest", "api_bank_sms_ingest", "mcp.mcp_endpoint"}
        if request.endpoint in open_endpoints:
            return
        # Admin logged in via existing /login has full access to everything
        if session.get("user"):
            return
        # CA logged in via /invoices/login is strictly locked to read-only /invoices view
        if session.get("user_role") == "ca":
            path = request.path or "/"
            parts = path.strip("/").split("/")
            is_allowed_ca = (
                request.method == "GET"
                and (
                    path in ("/invoices", "/invoices/", "/invoices/purchases", "/invoices/purchases/")
                    or (len(parts) == 2 and parts[0] == "invoices" and parts[1].isdigit())
                    or (len(parts) == 4 and parts[0] == "invoices" and parts[1] == "purchases" and parts[2].isdigit() and parts[3] == "file")
                )
            )
            if not is_allowed_ca:
                flash("CA account has read-only access to Tax Invoices & Purchase Bills only.", "warning")
                return redirect(url_for("invoices_list"))
            return
        if (request.path or "").startswith("/invoices"):
            return redirect(url_for("invoices_login"))
        return redirect(url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            u = (request.form.get("username") or "").strip()
            p = request.form.get("password") or ""
            remember = (request.form.get("remember") == "on")
            if LOGIN_PASS and u == LOGIN_USER and p == LOGIN_PASS:
                session["user"] = u
                session.permanent = remember
                return redirect(request.args.get("next") or url_for("index"))
            flash("Invalid credentials", "danger")
        return render_template_string(LOGIN_FORM)

    @app.route("/logout")
    def logout():
        was_ca = session.get("user_role") == "ca" and not session.get("user")
        session.clear()
        return redirect(url_for("invoices_login" if was_ca else "login"))

    def get_current_fy(date_obj=None):
        if not date_obj:
            date_obj = datetime.now()
        year = date_obj.year
        if date_obj.month >= 4:
            return f"{str(year)[-2:]}-{str(year+1)[-2:]}"
        else:
            return f"{str(year-1)[-2:]}-{str(year)[-2:]}"

    def fy_to_dates(fy_str):
        start_y = 2000 + int(fy_str.split('-')[0])
        end_y = 2000 + int(fy_str.split('-')[1])
        return f"{start_y}-04-01", f"{end_y}-03-31"

    def get_all_fys():
        current_y = datetime.now().year
        fys = []
        for y in range(2023, current_y + 2):
            d = datetime(y, 4, 1)
            fys.append(get_current_fy(d))
        return sorted(list(set(fys)), reverse=True)

    # Dashboard
    @app.route("/")
    def index():
        selected_fy = request.args.get("fy")
        all_fys = get_all_fys()
        if not selected_fy or selected_fy not in all_fys:
            selected_fy = get_current_fy()
            
        fy_start, fy_end = fy_to_dates(selected_fy)

        # --------------------------------------------------
        # Latest sales
        # --------------------------------------------------
        latest = Sale.query.order_by(
            Sale.date.desc(),
            Sale.id.desc()
        ).limit(10).all()

        # --------------------------------------------------
        # TOTAL SALES SUMMARY (Sales Side Only)
        # --------------------------------------------------
        totals = db.session.execute(
            text("""
            SELECT
                ROUND(SUM(qty_kg),2) AS total_qty,
                ROUND(SUM(sp),2) AS total_sp,
                ROUND(SUM(cp),2) AS total_cp,
                ROUND(SUM(freight),2) AS total_freight
            FROM (
                SELECT
                    sale.id,
                    SUM(sale_item.quantity_kg) qty_kg,
                    SUM(sale_item.selling_rate_per_kg * sale_item.quantity_kg) sp,
                    SUM(sale_item.cost_rate_per_kg * sale_item.quantity_kg) cp,
                    COALESCE(sale.freight,0) freight
                FROM sale
                JOIN sale_item ON sale_item.sale_id = sale.id
                WHERE sale.date >= :fy_start AND sale.date <= :fy_end
                GROUP BY sale.id
            ) per_sale
            """),
            {"fy_start": fy_start, "fy_end": fy_end}
        ).mappings().first()

        total_qty = float(totals["total_qty"] or 0)
        total_sp_sql = float(totals["total_sp"] or 0)
        total_cp_sql = float(totals["total_cp"] or 0)
        total_freight = float(totals["total_freight"] or 0)

        # --------------------------------------------------
        # MONTHLY SALES (LAST 6 MONTHS)
        # --------------------------------------------------
        monthly_raw = db.session.execute(
            text("""
            SELECT ym,
                ROUND(SUM(qty_kg),2) qty_kg,
                ROUND(SUM(sp),2) sp,
                ROUND(SUM(cp),2) cp,
                ROUND(SUM(freight),2) freight
            FROM (
                SELECT
                    strftime('%Y-%m', sale.date) ym,
                    sale.id,
                    SUM(sale_item.quantity_kg) qty_kg,
                    SUM(sale_item.selling_rate_per_kg * sale_item.quantity_kg) sp,
                    SUM(sale_item.cost_rate_per_kg * sale_item.quantity_kg) cp,
                    COALESCE(sale.freight,0) freight
                FROM sale
                JOIN sale_item ON sale_item.sale_id = sale.id
                GROUP BY sale.id
            ) per_sale
            GROUP BY ym
            ORDER BY ym DESC
            LIMIT 6
            """)
        ).mappings().all()

        given_expense_monthly = dict(
            db.session.query(
                func.strftime('%Y-%m', Expense.date),
                func.sum(Expense.amount)
            )
            .filter(Expense.is_given == True)
            .group_by(func.strftime('%Y-%m', Expense.date))
            .all()
        )

        not_given_expense_monthly = dict(
            db.session.query(
                func.strftime('%Y-%m', Expense.date),
                func.sum(Expense.amount)
            )
            .filter(Expense.is_given == False)
            .group_by(func.strftime('%Y-%m', Expense.date))
            .all()
        )

        water_rows = (
            db.session.query(
                func.strftime('%Y-%m', Sale.date).label('ym'),
                func.sum(SaleItem.quantity_kg * SaleItem.selling_rate_per_kg).label('profit'),
                func.sum(SaleItem.quantity_kg).label('qty'),
            )
            .join(Sale, SaleItem.sale_id == Sale.id)
            .join(Product, SaleItem.product_id == Product.id)
            .filter(func.lower(Product.name).contains('water'))
            .group_by(func.strftime('%Y-%m', Sale.date))
            .all()
        )
        water_profit_monthly = {r.ym: round(float(r.profit or 0), 2) for r in water_rows}
        water_qty_monthly = {r.ym: round(float(r.qty or 0), 2) for r in water_rows}

        monthly = []

        for m in monthly_raw:
            ym = m["ym"]
            qty = float(m["qty_kg"] or 0)
            sp = float(m["sp"] or 0)
            cp = float(m["cp"] or 0)
            freight = float(m["freight"] or 0)
            expense = float(given_expense_monthly.get(ym, 0) or 0)
            not_yet_given = float(not_given_expense_monthly.get(ym, 0) or 0)
            water_profit = water_profit_monthly.get(ym, 0.0)
            water_qty = water_qty_monthly.get(ym, 0.0)

            gross_pl = sp - (cp + freight)
            net_pl = gross_pl - (expense + not_yet_given)

            monthly.insert(0, { # Insert at 0 to get chronological order for charts
                "ym": ym,
                "qty_kg": qty,
                "sp": sp,
                "cp": cp,
                "freight": freight,
                "gross_pl": round(gross_pl, 2),
                "profit_per_kg": round(gross_pl / qty, 2) if qty > 0 else 0.0,
                "water_profit": water_profit,
                "water_qty": water_qty,
                "expense": round(expense, 2),
                "not_yet_given": round(not_yet_given, 2),
                "pl": round(net_pl, 2)
            })

        # Top 5 Clients by Revenue for Chart
        client_stats = {}
        for s in Sale.query.all():
            name = s.client_name
            client_stats[name] = client_stats.get(name, 0) + s.total_sp()
        
        top_clients = sorted(client_stats.items(), key=lambda x: x[1], reverse=True)[:5]
        chart_labels = [c[0] for c in top_clients]
        chart_values = [round(c[1], 2) for c in top_clients]

        # --------------------------------------------------
        # CURRENT MONTH DATA
        # --------------------------------------------------
        current_ym = datetime.now().strftime("%Y-%m")

        current = next(
            (m for m in monthly if m["ym"] == current_ym),
            {
                "qty_kg": 0,
                "sp": 0,
                "cp": 0,
                "freight": 0,
                "gross_pl": 0,
                "expense": round(float(given_expense_monthly.get(current_ym, 0) or 0), 2),
                "not_yet_given": round(float(not_given_expense_monthly.get(current_ym, 0) or 0), 2),
                "pl": 0
            }
        )

        current_gross_pl = current.get("gross_pl", 0)
        current_given_exp = current["expense"]
        current_not_given_exp = current.get("not_yet_given", 0)
        current_net_pl = round(current_gross_pl - (current_given_exp + current_not_given_exp), 2)

        # Past 2 calendar months avg profit/kg (Profit Before Expenses / Qty Sold)
        cur_yr, cur_mo = map(int, current_ym.split("-"))
        cur_month_start = date(cur_yr, cur_mo, 1)
        prev2_mo = cur_mo - 2
        prev2_yr = cur_yr
        if prev2_mo <= 0:
            prev2_mo += 12
            prev2_yr -= 1
        prev2_start = date(prev2_yr, prev2_mo, 1)
        prev2_sales = Sale.query.filter(Sale.date >= prev2_start, Sale.date < cur_month_start).all()
        prev2_qty = sum((s.total_qty or 0.0) for s in prev2_sales)
        prev2_gross_pl = sum((s.pl() or 0.0) for s in prev2_sales)
        avg_profit_per_kg = round(prev2_gross_pl / prev2_qty, 2) if prev2_qty > 0 else 0.0
        effective_rate = avg_profit_per_kg if avg_profit_per_kg > 0 else 1.0
        target_kg_left = 0 if current_net_pl >= 0 else round(abs(current_net_pl) / effective_rate)

        current_data = {
            "ym": current_ym,
            "qty": current["qty_kg"],
            "sp": current["sp"],
            "cp": current["cp"],
            "freight": current["freight"],
            "gross_pl": current_gross_pl,
            "expense": current_given_exp,
            "not_yet_given": current_not_given_exp,
            "pl": current_net_pl,
            "water_profit": water_profit_monthly.get(current_ym, 0.0),
            "water_qty": water_qty_monthly.get(current_ym, 0.0),
            "profit_per_kg": round(current_gross_pl / current["qty_kg"], 2) if (current["qty_kg"] or 0) > 0 else 0.0,
            "avg_profit_per_kg": avg_profit_per_kg,
            "effective_rate": effective_rate,
            "target_kg_left": target_kg_left,
            "target_ton_left": round(target_kg_left / 1000.0, 2),
            "qty_ton": round((current["qty_kg"] or 0.0) / 1000.0, 2),
        }

        # --------------------------------------------------
        # DASHBOARD METRICS (FIXED ACCOUNTING)
        # --------------------------------------------------
        sales = Sale.query.all()
        purchases = Purchase.query.all()

        total_expense = db.session.query(
            func.sum(Expense.amount)
        ).filter(
            Expense.date >= fy_start,
            Expense.date <= fy_end
        ).scalar() or 0

        total_sale_pending = round(sum(s.balance_due() for s in sales), 2)
        total_purchase_pending = round(sum(p.balance_due() for p in purchases), 2)

        stock_value = round(sum(p.current_stock_kg * p.valuation_rate for p in Product.query.all()), 2)
        
        bank_balance_setting = AppSetting.query.filter_by(key="bank_balance").first()
        bank_balance = float(bank_balance_setting.value) if bank_balance_setting and bank_balance_setting.value else 0.0

        cash_received = db.session.query(func.sum(CashLedger.amount)).filter(CashLedger.transaction_type == "Received").scalar() or 0.0
        cash_used = db.session.query(func.sum(CashLedger.amount)).filter(CashLedger.transaction_type == "Used").scalar() or 0.0
        cash_in_hand = round(cash_received - cash_used, 2)

        not_given_expenses = Expense.query.filter_by(is_given=False).order_by(Expense.date.desc(), Expense.id.desc()).all()
        not_yet_given_total = round(sum(e.amount for e in not_given_expenses), 2)

        net_working_capital = round(total_sale_pending + stock_value + bank_balance + cash_in_hand - total_purchase_pending - not_yet_given_total, 2)

        # ✅ Standardized Accounting (Sales - (Cost + Freight + Expense))
        total_sales_base = round(total_sp_sql, 2)
        total_cost_base = round(total_cp_sql, 2)
        total_net_profit = round(
            total_sales_base - (total_cost_base + total_freight + total_expense),
            2
        )

        # --------------------------------------------------
        # LOAN METRICS
        # --------------------------------------------------
        active_loans = Loan.query.filter_by(is_closed=False).all()
        loan_given_out  = round(sum(l.outstanding() for l in active_loans if l.loan_type == "given"), 2)
        loan_taken_out  = round(sum(l.outstanding() for l in active_loans if l.loan_type == "taken"), 2)
        loan_active_count = len(active_loans)
        
        active_monthly_taken = [l for l in active_loans if l.loan_type == 'taken' and l.payment_frequency == 'monthly']
        monthly_loans_count = len(active_monthly_taken)
        
        monthly_emi_amount = 0
        for l in active_monthly_taken:
            left = l.emis_left()
            if left > 0:
                monthly_emi_amount += (l.outstanding() / left)
        monthly_emi_amount = round(monthly_emi_amount, 2)
        
        emi_paid_this_month = 0
        emi_paid_map = {}
        if active_monthly_taken:
            loan_ids = [l.id for l in active_monthly_taken]
            emi_paid_raw = db.session.query(
                LoanRepayment.loan_id,
                func.sum(LoanRepayment.amount)
            ).filter(
                LoanRepayment.loan_id.in_(loan_ids),
                db.func.strftime('%Y-%m', LoanRepayment.date) == current_ym
            ).group_by(LoanRepayment.loan_id).all()
            
            for row in emi_paid_raw:
                emi_paid_map[row[0]] = float(row[1])
                emi_paid_this_month += float(row[1])
        
        total_emi_left = max(0, monthly_emi_amount - emi_paid_this_month)

        # --------------------------------------------------
        # SALARY METRICS
        # --------------------------------------------------
        employees = Employee.query.all()
        salary_paid_raw = db.session.query(
            Expense.employee_id,
            func.sum(Expense.amount)
        ).filter(
            Expense.employee_id.isnot(None),
            db.func.strftime('%Y-%m', Expense.date) == current_ym
        ).group_by(Expense.employee_id).all()
        
        salary_paid_map = {row[0]: row[1] for row in salary_paid_raw}
        total_salary_left = sum(max(0, emp.monthly_salary - salary_paid_map.get(emp.id, 0)) for emp in employees)

        # Target Left also accounts for remaining unpaid salary this month
        net_after_salary = round(current_net_pl - total_salary_left, 2)
        target_kg_left = 0 if net_after_salary >= 0 else round(abs(net_after_salary) / effective_rate)
        current_data["target_kg_left"] = target_kg_left
        current_data["target_ton_left"] = round(target_kg_left / 1000.0, 2)
        
        # --------------------------------------------------
        # TARGET METRICS
        # --------------------------------------------------
        recurring_expenses_list = RecurringExpense.query.all()
        recurring_misc_target = sum(re.amount for re in recurring_expenses_list)
        
        recurring_category_names = [re.name for re in recurring_expenses_list]
        recurring_paid_map = {}
        if recurring_category_names:
            recurring_paid_raw = db.session.query(
                Expense.category,
                func.sum(Expense.amount)
            ).filter(
                Expense.category.in_(recurring_category_names),
                db.func.strftime('%Y-%m', Expense.date) == current_ym
            ).group_by(Expense.category).all()
            for row in recurring_paid_raw:
                recurring_paid_map[row[0]] = float(row[1])
                
        recurring_misc_left = 0
        recurring_misc_paid_capped = 0
        for re in recurring_expenses_list:
            paid = recurring_paid_map.get(re.name, 0)
            left = max(0, re.amount - paid)
            recurring_misc_left += left
            recurring_misc_paid_capped += min(re.amount, paid)
            
        recurring_misc = recurring_misc_target
        
        total_salary_target = sum(emp.monthly_salary for emp in employees)
        
        total_monthly_target = total_salary_target + monthly_emi_amount + recurring_misc
        
        # Achieved: How much of the fixed costs have been paid this month
        salary_paid = total_salary_target - total_salary_left
        emi_paid = monthly_emi_amount - total_emi_left
        target_earned = salary_paid + emi_paid + recurring_misc_paid_capped
            
        target_remaining = max(0, total_monthly_target - target_earned)
        target_progress = 0
        if total_monthly_target > 0:
            target_progress = min(100, int((target_earned / total_monthly_target) * 100))

        products = Product.query.order_by(Product.current_stock_kg.desc()).limit(3).all()

        # --------------------------------------------------
        # MONTHLY SALES FORECASTER (TONS, LAST 3 MONTHS)
        # --------------------------------------------------
        import calendar
        today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        days_in_month = calendar.monthrange(cur_yr, cur_mo)[1]
        today_day = min(today_ist.day, days_in_month) if (today_ist.year == cur_yr and today_ist.month == cur_mo) else days_in_month

        # Previous 3 calendar months start/end
        prev3_months = []
        y_tmp, m_tmp = cur_yr, cur_mo
        for _ in range(3):
            m_tmp -= 1
            if m_tmp <= 0:
                m_tmp = 12
                y_tmp -= 1
            m_days = calendar.monthrange(y_tmp, m_tmp)[1]
            prev3_months.append((date(y_tmp, m_tmp, 1), date(y_tmp, m_tmp, m_days)))

        earliest_prev3 = prev3_months[-1][0]
        cur_next_yr, cur_next_mo = (cur_yr + 1, 1) if cur_mo == 12 else (cur_yr, cur_mo + 1)
        cur_next_start = date(cur_next_yr, cur_next_mo, 1)

        fc_sales = Sale.query.filter(Sale.date >= earliest_prev3, Sale.date < cur_next_start).all()

        # Accumulate daily kg per (year, month)
        daily_kg = {}
        for s in fc_sales:
            key = (s.date.year, s.date.month)
            if key not in daily_kg:
                daily_kg[key] = [0.0] * 32
            daily_kg[key][s.date.day] += (s.total_qty or 0.0)

        # Average cumulative tons across the 3 prior months
        avg3_series = []
        prev3_cum = []
        for ms, _me in prev3_months:
            arr = daily_kg.get((ms.year, ms.month), [0.0] * 32)
            cum = []
            running = 0.0
            for d in range(1, days_in_month + 1):
                running += arr[d] if d < len(arr) else 0.0
                cum.append(running / 1000.0)
            prev3_cum.append(cum)
        for idx in range(days_in_month):
            avg3_series.append(round(sum(c[idx] for c in prev3_cum) / 3.0, 2))

        # Actual cumulative tons this month up to today_day
        cur_arr = daily_kg.get((cur_yr, cur_mo), [0.0] * 32)
        actual_series = []
        running = 0.0
        for d in range(1, days_in_month + 1):
            if d <= today_day:
                running += cur_arr[d]
                actual_series.append(round(running / 1000.0, 2))
            else:
                actual_series.append(None)

        actual_so_far = actual_series[today_day - 1] if today_day >= 1 else 0.0
        daily_rate = (actual_so_far / today_day) if today_day > 0 else 0.0
        projected_series = []
        for d in range(1, days_in_month + 1):
            if d < today_day:
                projected_series.append(None)
            elif d == today_day:
                projected_series.append(actual_so_far)
            else:
                projected_series.append(round(actual_so_far + daily_rate * (d - today_day), 2))

        avg3_total = avg3_series[-1] if avg3_series else 0.0
        avg3_expected_today = avg3_series[today_day - 1] if today_day >= 1 else 0.0
        projected_month_end = projected_series[-1] if projected_series else actual_so_far
        pace_diff = round(actual_so_far - avg3_expected_today, 2)

        forecast_data = {
            "labels": [f"Day {d}" for d in range(1, days_in_month + 1)],
            "avg3_series": avg3_series,
            "actual_series": actual_series,
            "projected_series": projected_series,
            "actual_so_far": actual_so_far,
            "projected_month_end": projected_month_end,
            "avg3_total": avg3_total,
            "avg3_expected_today": avg3_expected_today,
            "pace_diff": pace_diff,
            "today_day": today_day,
            "days_in_month": days_in_month,
        }

        # --------------------------------------------------
        # RENDER
        # --------------------------------------------------
        return render_template(
            "index.html",
            total_qty=round(total_qty, 2),
            total_cp=total_cost_base,
            total_sp=total_sales_base,
            total_profit=total_net_profit,
            total_freight=round(total_freight, 2),

            stock_value=stock_value,
            bank_balance=bank_balance,
            cash_in_hand=cash_in_hand,
            not_yet_given_total=not_yet_given_total,
            not_given_expenses_count=len(not_given_expenses),
            net_working_capital=net_working_capital,

            latest=latest,
            monthly=monthly,
            current_data=current_data,
            forecast_data=forecast_data,
            products=products,
            total_net_profit=total_net_profit,
            total_sale_pending=total_sale_pending,
            total_purchase_pending=total_purchase_pending,
            
            selected_fy=selected_fy,
            all_fys=all_fys,
            total_expense=round(total_expense, 2),
            total_salary_left=round(total_salary_left, 2),
            chart_labels=json.dumps(chart_labels),
            chart_values=json.dumps(chart_values),

            loan_given_out=loan_given_out,
            loan_taken_out=loan_taken_out,
            loan_active_count=loan_active_count,
            monthly_loans_count=monthly_loans_count,
            monthly_emi_amount=monthly_emi_amount,
            total_emi_left=total_emi_left,
            
            total_salary_target=total_salary_target,
            total_monthly_target=total_monthly_target,
            target_earned=target_earned,
            target_remaining=target_remaining,
            target_progress=target_progress,
            recurring_misc=recurring_misc,
            recurring_misc_left=recurring_misc_left,
            
            employees=employees,
            salary_paid_map=salary_paid_map,
            active_monthly_taken=active_monthly_taken,
            emi_paid_map=emi_paid_map,
            recurring_expenses_list=recurring_expenses_list,
            recurring_paid_map=recurring_paid_map
        )

    # Clients
    @app.route("/clients")
    def clients_list():
        q = (request.args.get("q") or "").strip()
        query = Client.query
        if q:
            query = query.filter(Client.name.ilike(f"%{q}%"))
        rows = query.order_by(Client.name.asc()).all()

        # Compute outstanding balance and last order date per client for display
        balances = {}
        last_orders = {}
        for c in rows:
            sales = Sale.query.filter_by(client_name=c.name).all()
            total_sales = sum(s.total_amount() for s in sales)
            total_received = sum(s.total_received() for s in sales)
            balances[c.id] = round(c.opening_balance + total_sales - total_received, 2)
            
            # Find last order date
            last_sale = Sale.query.filter_by(client_name=c.name).order_by(Sale.date.desc()).first()
            last_purch = Purchase.query.filter_by(vendor_name=c.name).order_by(Purchase.date.desc()).first()
            
            dates = []
            if last_sale: dates.append(last_sale.date)
            if last_purch: dates.append(last_purch.date)
            
            # default to min date if no orders so they appear at the bottom
            last_orders[c.id] = max(dates) if dates else datetime.min.date()

        # Sort by most recent order date descending
        rows.sort(key=lambda x: last_orders[x.id], reverse=True)

        return render_template("clients_list.html", rows=rows, q=q, balances=balances, last_orders=last_orders)


    @app.route("/clients/new", methods=["GET", "POST"])
    @app.route("/clients/<int:client_id>/edit", methods=["GET", "POST"])
    def clients_form(client_id=None):
        client = Client.query.get(client_id) if client_id else None
        if request.method == "POST":
            print(request.form.get("name"))
            print(request.form.get("address"))
            name = (request.form.get("name") or "").strip()
            address = (request.form.get("address") or "").strip()
            shipping_address = (request.form.get("shipping_address") or "").strip()
            gst = (request.form.get("gst") or "").strip().upper()
            phone = (request.form.get("phone") or "").strip()
            state = (request.form.get("state") or "").strip()
            state_code = INDIAN_STATE_CODE_MAP.get(state.lower(), "") if state else ""
            shipping_state = (request.form.get("shipping_state") or "").strip()
            shipping_state_code = INDIAN_STATE_CODE_MAP.get(shipping_state.lower(), "") if shipping_state else ""
            opening_balance = _to_float(request.form.get("opening_balance"), 0.0)
            is_client = request.form.get("is_client") == "on"
            is_vendor = request.form.get("is_vendor") == "on"
            is_other = request.form.get("is_other") == "on"
            is_active = request.form.get("is_active") == "on"
            is_black = request.form.get("is_black") == "on"
            update_past_sales = request.form.get("update_past_sales_black") == "on"
            update_past_from_str = (request.form.get("update_past_sales_from") or "").strip()
            
            if not name:
                flash("Client name is required", "danger")
                return render_template("clients_form.html", client=client)
            try:
                updated_sales_count = 0
                if not client:
                    client = Client(name=name, address=address, shipping_address=shipping_address or None, gst=gst, phone=phone, state=state or None, state_code=state_code or None, shipping_state=shipping_state or None, shipping_state_code=shipping_state_code or None, opening_balance=opening_balance, is_client=is_client, is_vendor=is_vendor, is_other=is_other, is_active=is_active, is_black=is_black)
                    db.session.add(client)
                else:
                    if client.name != name:
                        old_name = client.name
                        # update all sales with the old client name
                        for s in Sale.query.filter_by(client_name=old_name).all():
                            s.client_name = name
                        # update all cash ledger entries
                        for c in CashLedger.query.filter_by(client_name=old_name).all():
                            c.client_name = name
                        # update all purchases
                        for p in Purchase.query.filter_by(vendor_name=old_name).all():
                            p.vendor_name = name
                        # update all vendor collections
                        for v in VendorCollection.query.filter_by(vendor_name=old_name).all():
                            v.vendor_name = name
                    client.name = name
                    client.address = address
                    client.shipping_address = shipping_address or None
                    client.gst = gst
                    client.phone = phone
                    client.state = state or None
                    client.state_code = state_code or None
                    client.shipping_state = shipping_state or None
                    client.shipping_state_code = shipping_state_code or None
                    client.opening_balance = opening_balance
                    client.is_client = is_client
                    client.is_vendor = is_vendor
                    client.is_other = is_other
                    client.is_active = is_active
                    client.is_black = is_black

                    # Optional: tag past sales' is_black flag ONLY (never touches amounts or stock)
                    if update_past_sales:
                        sq = Sale.query.filter_by(client_name=client.name)
                        if update_past_from_str:
                            try:
                                sq = sq.filter(Sale.date >= _parse_date(update_past_from_str))
                            except Exception:
                                pass
                        for s in sq.all():
                            if bool(s.is_black) != is_black:
                                s.is_black = is_black
                                updated_sales_count += 1

                commit_or_rollback()
                if update_past_sales:
                    flash(f"Client saved and updated Is Black flag on {updated_sales_count} past sale(s) (no amounts or stock changed).", "success")
                else:
                    flash("Client saved", "success")
                return redirect(url_for("clients_list"))
            except Exception as exc:
                flash(f"Error: {exc}", "danger")
        return render_template("clients_form.html", client=client)

    @app.route("/clients/<int:client_id>/delete", methods=["POST"])
    def clients_delete(client_id):
        client = Client.query.get_or_404(client_id)
        try:
            db.session.delete(client)
            commit_or_rollback()
            flash("Client deleted", "info")
        except Exception as exc:
            flash(f"Error: {exc}", "danger")
        return redirect(url_for("clients_list"))

    
    @app.route("/sales-payments")
    def sales_payments():

        status_filter = request.args.get("status", "pending")
        q_list = [v for v in request.args.getlist("q") if v.strip()]

        active_client_names = {c.name for c in Client.query.filter_by(is_active=True, is_client=True).all()}
        all_sales = [s for s in Sale.query.order_by(Sale.date.desc()).all() if s.client_name in active_client_names]

        if status_filter == "paid":
            sales = [s for s in all_sales if s.payment_status() == "Paid"]
        elif status_filter == "unpaid":
            sales = [s for s in all_sales if s.payment_status() == "Unpaid"]
        elif status_filter == "partial":
            sales = [s for s in all_sales if s.payment_status() == "Partial"]
        else:
            sales = [s for s in all_sales if s.payment_status() in ["Unpaid", "Partial"]]

        if q_list:
            sales = [s for s in sales if s.client_name in q_list]

        clients = Client.query.filter_by(is_active=True).order_by(Client.name).all()

        sales_page, pagination = paginate_items(sales)
        return render_template(
            "sales_payments.html",
            sales=sales_page,
            pagination=pagination,
            status_filter=status_filter,
            q_list=q_list,
            clients=clients
        )



    @app.route("/sale/<int:sale_id>/payment", methods=["GET","POST"])
    def add_sale_payment(sale_id):

        sale = Sale.query.get_or_404(sale_id)

        if request.method == "POST":

            amount = float(request.form.get("amount"))
            date = datetime.strptime(
                request.form.get("date"), "%Y-%m-%d"
            ).date()

            mode = request.form.get("mode")
            notes = request.form.get("notes")

            payment = SalePayment(
                sale_id=sale.id,
                amount=amount,
                date=date,
                mode=mode,
                notes=notes
            )

            db.session.add(payment)
            db.session.commit()

            flash("Payment recorded", "success")
            return redirect(url_for("party_ledger", party_type="client", name=sale.client_name))

        return render_template(
            "sale_payment_form.html",
            sale=sale
        )

    @app.route("/client/<int:client_id>/collection", methods=["GET", "POST"])
    def add_client_collection(client_id):
        client = Client.query.get_or_404(client_id)
        if request.method == "POST":
            try:
                amount = float(request.form.get("amount"))
                date_str = request.form.get("date")
                date = datetime.strptime(date_str, "%Y-%m-%d").date()
                mode = request.form.get("mode")
                notes = request.form.get("notes")
                selected_invoice_ids = request.form.getlist("invoice_ids")

                collection = ClientCollection(
                    client_id=client.id,
                    amount=amount,
                    date=date,
                    mode=mode,
                    notes=notes
                )
                db.session.add(collection)
                db.session.flush() # To get collection.id

                if selected_invoice_ids:
                    for sid in selected_invoice_ids:
                        sale = Sale.query.get(int(sid))
                        if sale:
                            # Create a payment for this specific sale linked to the collection
                            # We'll pay the full balance of the sale from this collection
                            # unless the collection amount is smaller (but UI auto-sums, so it should match)
                            bal = sale.balance_due()
                            if bal > 0:
                                payment = SalePayment(
                                    sale_id=sale.id,
                                    date=date,
                                    amount=bal,
                                    mode=mode,
                                    notes=f"Bulk Payment via Collection #{collection.id}",
                                    collection_id=collection.id
                                )
                                db.session.add(payment)

                db.session.commit()

                flash(f"Recorded bulk payment of ₹{amount:,.2f} from {client.name}", "success")
                return redirect(url_for("party_ledger", party_type="client", name=client.name))
            except Exception as e:
                db.session.rollback()
                flash(f"Error recording collection: {str(e)}", "danger")

        # GET: Fetch pending invoices
        all_sales = Sale.query.filter_by(client_name=client.name).all()
        pending_invoices = [s for s in all_sales if s.balance_due() > 0]

        return render_template(
            "client_collection_form.html",
            client=client,
            pending_invoices=pending_invoices,
            linked_sale_ids=[],
            current_date=datetime.now().strftime("%Y-%m-%d")
        )

    @app.route("/client/collection/<int:collection_id>/edit", methods=["GET", "POST"])
    def edit_client_collection(collection_id):
        collection = ClientCollection.query.get_or_404(collection_id)
        client = collection.client
        if request.method == "POST":
            try:
                collection.amount = float(request.form.get("amount"))
                date_str = request.form.get("date")
                collection.date = datetime.strptime(date_str, "%Y-%m-%d").date()
                collection.mode = request.form.get("mode")
                collection.notes = request.form.get("notes")
                selected_invoice_ids = request.form.getlist("invoice_ids")

                # Remove old payments linked to this collection
                SalePayment.query.filter_by(collection_id=collection.id).delete()
                db.session.flush()

                if selected_invoice_ids:
                    for sid in selected_invoice_ids:
                        sale = Sale.query.get(int(sid))
                        if sale:
                            bal = sale.balance_due()
                            if bal > 0:
                                payment = SalePayment(
                                    sale_id=sale.id,
                                    date=collection.date,
                                    amount=bal,
                                    mode=collection.mode,
                                    notes=f"Bulk Payment via Collection #{collection.id} (Updated)",
                                    collection_id=collection.id
                                )
                                db.session.add(payment)

                db.session.commit()
                flash("Bulk payment updated successfully", "success")
                return redirect(url_for("party_ledger", party_type="client", name=client.name))
            except Exception as e:
                db.session.rollback()
                flash(f"Error updating collection: {str(e)}", "danger")

        # GET: Fetch pending invoices + those currently linked to this collection
        all_sales = Sale.query.filter_by(client_name=client.name).all()
        # An invoice is "available" if it has a balance OR if it's already linked to this collection
        linked_sale_ids = [p.sale_id for p in collection.payments]
        pending_invoices = [s for s in all_sales if s.balance_due() > 0 or s.id in linked_sale_ids]

        return render_template(
            "client_collection_form.html",
            client=client,
            collection=collection,
            linked_sale_ids=linked_sale_ids,
            pending_invoices=pending_invoices,
            current_date=collection.date.strftime("%Y-%m-%d")
        )

    @app.route("/client/collection/<int:collection_id>/delete")
    def delete_client_collection(collection_id):
        collection = ClientCollection.query.get_or_404(collection_id)
        client_name = collection.client.name
        try:
            # SalePayment records will be deleted via cascade
            db.session.delete(collection)
            db.session.commit()
            flash("Bulk payment deleted successfully", "warning")
        except Exception as e:
            db.session.rollback()
            flash(f"Error deleting collection: {str(e)}", "danger")
        
        return redirect(url_for("party_ledger", party_type="client", name=client_name))

    # -----------------------------------------------------------------------
    # Vendor Bulk Payments (VendorCollection)
    # -----------------------------------------------------------------------

    @app.route("/vendor/<path:vendor_name>/collection", methods=["GET", "POST"])
    def add_vendor_collection(vendor_name):
        if request.method == "POST":
            try:
                amount = float(request.form.get("amount"))
                date = datetime.strptime(request.form.get("date"), "%Y-%m-%d").date()
                mode = request.form.get("mode")
                notes = request.form.get("notes")
                selected_ids = request.form.getlist("invoice_ids")

                collection = VendorCollection(
                    vendor_name=vendor_name,
                    amount=amount,
                    date=date,
                    mode=mode,
                    notes=notes
                )
                db.session.add(collection)
                db.session.flush()

                if selected_ids:
                    for pid in selected_ids:
                        purchase = Purchase.query.get(int(pid))
                        if purchase:
                            bal = purchase.balance_due()
                            if bal > 0:
                                pay = PurchasePayment(
                                    purchase_id=purchase.id,
                                    date=date,
                                    amount=bal,
                                    mode=mode,
                                    notes=f"Bulk Payment via VendorCollection #{collection.id}",
                                    collection_id=collection.id
                                )
                                db.session.add(pay)

                db.session.commit()
                flash(f"Recorded bulk payment of \u20b9{amount:,.2f} to {vendor_name}", "success")
                return redirect(url_for("party_ledger", party_type="vendor", name=vendor_name))
            except Exception as e:
                db.session.rollback()
                flash(f"Error recording vendor payment: {str(e)}", "danger")

        all_purchases = Purchase.query.filter_by(vendor_name=vendor_name).all()
        pending_invoices = [p for p in all_purchases if p.balance_due() > 0]
        return render_template(
            "vendor_collection_form.html",
            vendor_name=vendor_name,
            pending_invoices=pending_invoices,
            linked_purchase_ids=[],
            current_date=datetime.now().strftime("%Y-%m-%d")
        )

    @app.route("/vendor/collection/<int:collection_id>/edit", methods=["GET", "POST"])
    def edit_vendor_collection(collection_id):
        collection = VendorCollection.query.get_or_404(collection_id)
        vendor_name = collection.vendor_name
        if request.method == "POST":
            try:
                collection.amount = float(request.form.get("amount"))
                collection.date = datetime.strptime(request.form.get("date"), "%Y-%m-%d").date()
                collection.mode = request.form.get("mode")
                collection.notes = request.form.get("notes")
                selected_ids = request.form.getlist("invoice_ids")

                # Remove old linked payments
                PurchasePayment.query.filter_by(collection_id=collection.id).delete()
                db.session.flush()

                if selected_ids:
                    for pid in selected_ids:
                        purchase = Purchase.query.get(int(pid))
                        if purchase:
                            bal = purchase.balance_due()
                            if bal > 0:
                                pay = PurchasePayment(
                                    purchase_id=purchase.id,
                                    date=collection.date,
                                    amount=bal,
                                    mode=collection.mode,
                                    notes=f"Bulk Payment via VendorCollection #{collection.id} (Updated)",
                                    collection_id=collection.id
                                )
                                db.session.add(pay)

                db.session.commit()
                flash("Vendor bulk payment updated", "success")
                return redirect(url_for("party_ledger", party_type="vendor", name=vendor_name))
            except Exception as e:
                db.session.rollback()
                flash(f"Error updating vendor payment: {str(e)}", "danger")

        linked_purchase_ids = [p.purchase_id for p in collection.payments]
        all_purchases = Purchase.query.filter_by(vendor_name=vendor_name).all()
        pending_invoices = [p for p in all_purchases if p.balance_due() > 0 or p.id in linked_purchase_ids]
        return render_template(
            "vendor_collection_form.html",
            vendor_name=vendor_name,
            collection=collection,
            pending_invoices=pending_invoices,
            linked_purchase_ids=linked_purchase_ids,
            current_date=collection.date.strftime("%Y-%m-%d")
        )

    @app.route("/vendor/collection/<int:collection_id>/delete")
    def delete_vendor_collection(collection_id):
        collection = VendorCollection.query.get_or_404(collection_id)
        vendor_name = collection.vendor_name
        try:
            db.session.delete(collection)  # cascades PurchasePayment rows
            db.session.commit()
            flash("Vendor bulk payment deleted", "warning")
        except Exception as e:
            db.session.rollback()
            flash(f"Error deleting vendor payment: {str(e)}", "danger")
        return redirect(url_for("party_ledger", party_type="vendor", name=vendor_name))

    @app.route("/sale/<int:sale_id>/payments")
    def sale_payments_detail(sale_id):

        sale = Sale.query.get_or_404(sale_id)

        payments = SalePayment.query.filter_by(
            sale_id=sale.id
        ).order_by(SalePayment.date.desc()).all()

        return render_template(
            "sale_payments_detail.html",
            sale=sale,
            payments=payments
        )

    @app.route("/sale/payment/<int:payment_id>/delete", methods=["POST"])
    def delete_sale_payment(payment_id):
        payment = SalePayment.query.get_or_404(payment_id)
        sale_id = payment.sale_id
        try:
            db.session.delete(payment)
            db.session.commit()
            flash("Payment deleted", "info")
        except Exception as exc:
            db.session.rollback()
            flash(f"Error: {exc}", "danger")
        return redirect(url_for("sale_payments_detail", sale_id=sale_id))

    
    @app.route("/ledger")
    def ledger_list():
        # Just a redirect or a simple search page for parties
        q = (request.args.get("q") or "").strip()
        clients = Client.query.filter_by(is_active=True).order_by(Client.name).all()
        return render_template("ledger_list.html", clients=clients, q=q)

    @app.route("/ledger/<party_type>/<path:name>")
    def party_ledger(party_type, name):
        # name can be a single name or a comma-separated list
        is_multi = request.args.get("multi") == "1"
        names = name.split(",") if is_multi else [name]
        
        transactions = []
        total_billed = 0
        total_paid = 0
        display_name = ", ".join(names) if len(names) > 1 else names[0]

        for n in names:
            n = n.strip()
            # 1. Opening Balance
            client_obj = Client.query.filter_by(name=n).first()
            opening_bal = client_obj.opening_balance if client_obj else 0.0
            
            if opening_bal != 0:
                transactions.append({
                    "date": None,
                    "desc": f"Opening Balance ({n})" if is_multi else "Opening Balance",
                    "ref": "",
                    "debit": opening_bal if opening_bal > 0 else 0,
                    "credit": abs(opening_bal) if opening_bal < 0 else 0,
                    "party_name": n
                })

            if party_type == "client":
                sales = Sale.query.filter_by(client_name=n).all()
                for s in sales:
                    amt = s.total_amount()
                    total_billed += amt
                    balance = s.balance_due()
                    status = "Paid" if balance <= 0 else ("Partial" if balance < amt else "Pending")
                    transactions.append({
                        "date": s.date,
                        "desc": f"Sale #{s.id} ({n})" if is_multi else f"Sale Invoice #{s.id}",
                        "ref": f"/sales/{s.id}/edit",
                        "debit": amt,
                        "credit": 0,
                        "id_for_sort": s.id,
                        "party_name": n,
                        "payment_status": status,
                        "sale_id": s.id
                    })
                    for p in s.payments:
                        if p.collection_id:
                            continue # Linked to a bulk payment, handled below
                        total_paid += p.amount
                        transactions.append({
                            "date": p.date,
                            "desc": f"Payment Recd (Inv #{s.id})",
                            "ref": f"/sale/{s.id}/payments",
                            "debit": 0,
                            "credit": p.amount,
                            "id_for_sort": p.id,
                            "party_name": n
                        })
                # 3. Direct Collections (Account Payments)
                if client_obj:
                    for c in client_obj.collections:
                        total_paid += c.amount
                        # Grouped description
                        inv_ids = [str(p.sale_id) for p in c.payments]
                        desc = f"Direct Payment ({c.mode})" if c.mode else "Direct Payment"
                        if inv_ids:
                            desc = f"Bulk Payment ({c.mode or 'N/A'}) - Invoices: " + ", ".join(inv_ids)
                        
                        transactions.append({
                            "date": c.date,
                            "desc": desc,
                            "ref": "",
                            "debit": 0,
                            "credit": c.amount,
                            "id_for_sort": -c.id,
                            "party_name": n,
                            "collection_id": c.id
                        })
            else: # vendor
                purchases = Purchase.query.filter_by(vendor_name=n).all()
                for p_rec in purchases:
                    cost = p_rec.total_cost()
                    total_billed += cost
                    balance = p_rec.balance_due()
                    status = "Paid" if balance <= 0 else ("Partial" if balance < cost else "Pending")
                    transactions.append({
                        "date": p_rec.date,
                        "desc": f"Purchase #{p_rec.id} ({n})" if is_multi else f"Purchase Invoice #{p_rec.id}",
                        "ref": f"/purchase/{p_rec.id}/edit",
                        "debit": 0,
                        "credit": cost,
                        "id_for_sort": p_rec.id,
                        "party_name": n,
                        "payment_status": status,
                        "purchase_id": p_rec.id
                    })
                    for pay in p_rec.payments:
                        if pay.collection_id:
                            continue  # Handled as a bulk payment row below
                        total_paid += pay.amount
                        transactions.append({
                            "date": pay.date,
                            "desc": f"Payment Paid (Inv #{p_rec.id})",
                            "ref": f"/purchase/{p_rec.id}/payments",
                            "debit": pay.amount,
                            "credit": 0,
                            "id_for_sort": pay.id,
                            "party_name": n
                        })

                # Vendor bulk payments
                vendor_collections = VendorCollection.query.filter_by(vendor_name=n).all()
                for vc in vendor_collections:
                    total_paid += vc.amount
                    inv_ids = [str(p.purchase_id) for p in vc.payments]
                    desc = f"Bulk Payment ({vc.mode or 'N/A'})"
                    if inv_ids:
                        desc = f"Bulk Payment ({vc.mode or 'N/A'}) - Invoices: " + ", ".join(inv_ids)
                    transactions.append({
                        "date": vc.date,
                        "desc": desc,
                        "ref": "",
                        "debit": vc.amount,
                        "credit": 0,
                        "id_for_sort": -vc.id,
                        "party_name": n,
                        "vendor_collection_id": vc.id
                    })

        # Sort: Opening balances first (date=None), then by date, then by ID
        def sort_key(t):
            # Use a very early date for opening balances
            d = t["date"] or datetime(1900, 1, 1).date()
            return (d, t.get("id_for_sort", 0))

        transactions.sort(key=sort_key)

        # Apply Month Filter & Rolling Opening Balance
        month_filter = request.args.get("month")
        if month_filter:
            try:
                filter_yr, filter_mo = map(int, month_filter.split("-"))
                filter_start = date(filter_yr, filter_mo, 1)
            except Exception:
                filter_start = None
        else:
            filter_start = None

        if filter_start:
            pre_txs = []
            selected_txs = []
            for t in transactions:
                if t["date"] is None or t["date"] < filter_start:
                    pre_txs.append(t)
                elif t["date"].year == filter_yr and t["date"].month == filter_mo:
                    selected_txs.append(t)
            
            # Recalculate opening balance
            pre_debit = sum(t["debit"] for t in pre_txs)
            pre_credit = sum(t["credit"] for t in pre_txs)
            
            if party_type == "client":
                net_opening = pre_debit - pre_credit
                new_opening_tx = {
                    "date": None,
                    "desc": f"Opening Balance / Carry Forward (as of {filter_start.strftime('%d-%b-%Y')})",
                    "ref": "",
                    "debit": max(0.0, net_opening),
                    "credit": max(0.0, -net_opening),
                    "party_name": display_name
                }
            else: # vendor
                net_opening = pre_credit - pre_debit
                new_opening_tx = {
                    "date": None,
                    "desc": f"Opening Balance / Carry Forward (as of {filter_start.strftime('%d-%b-%Y')})",
                    "ref": "",
                    "debit": max(0.0, -net_opening),
                    "credit": max(0.0, net_opening),
                    "party_name": display_name
                }
            
            transactions = [new_opening_tx] + selected_txs

        # Recalculate Billed and Paid for the selected transactions (excluding opening balance)
        total_billed = 0
        total_paid = 0
        for t in transactions:
            if t["date"] is not None:
                if party_type == "client":
                    total_billed += t["debit"]
                    total_paid += t["credit"]
                else:
                    total_billed += t["credit"]
                    total_paid += t["debit"]

        # Calculate Running Balance
        running = 0
        for t in transactions:
            if party_type == "client":
                running += (t["debit"] - t["credit"])
            else:
                running += (t["credit"] - t["debit"])
            t["balance"] = round(running, 2)

        # Detect if party exists on the other side (client↔vendor)
        if party_type == "client":
            other_side_count = Purchase.query.filter_by(vendor_name=display_name).count()
        else:
            other_side_count = Sale.query.filter_by(client_name=display_name).count()

        return render_template(
            "ledger.html",
            name=display_name,
            party_type=party_type.capitalize(),
            transactions=transactions,
            total_billed=round(total_billed, 2),
            total_paid=round(total_paid, 2),
            net_balance=round(running, 2),
            is_multi=is_multi,
            client_obj=client_obj if party_type == "client" else None,
            other_side_count=other_side_count,
            month_filter=month_filter
        )

    @app.route("/ledger/<party_type>/<path:name>/export")
    def party_ledger_export(party_type, name):
        party_type = (party_type or "client").lower()
        today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        default_to = today_ist
        m_back = today_ist.month - 3
        y_back = today_ist.year
        if m_back <= 0:
            m_back += 12
            y_back -= 1
        import calendar
        max_d = calendar.monthrange(y_back, m_back)[1]
        default_from = date(y_back, m_back, min(today_ist.day, max_d))

        from_str = (request.args.get("from_date") or "").strip()
        to_str = (request.args.get("to_date") or "").strip()
        try:
            from_date = datetime.strptime(from_str, "%Y-%m-%d").date() if from_str else default_from
        except ValueError:
            from_date = default_from
        try:
            to_date = datetime.strptime(to_str, "%Y-%m-%d").date() if to_str else default_to
        except ValueError:
            to_date = default_to

        is_multi = request.args.get("multi") == "1"
        names = [n.strip() for n in name.split(",")] if is_multi else [name]
        display_name = " + ".join(names) if is_multi else name

        client_obj = Client.query.filter_by(name=names[0]).first()
        profile = _get_invoice_profile()

        # Pre-map linked TaxInvoice numbers by sale_id (only part after '/')
        inv_no_by_sale = {}
        try:
            for ti in TaxInvoice.query.filter(TaxInvoice.linked_sale_id.isnot(None)).all():
                if not ti.is_cancelled and ti.invoice_no:
                    raw_no = ti.invoice_no.strip()
                    short_no = raw_no.rsplit("/", 1)[-1].strip() if "/" in raw_no else raw_no
                    inv_no_by_sale[ti.linked_sale_id] = short_no
        except Exception:
            pass

        raw_txs = []
        opening_debit = 0.0
        opening_credit = 0.0

        for n in names:
            c_rec = Client.query.filter_by(name=n).first()
            ob = float(c_rec.opening_balance or 0.0) if c_rec else 0.0
            if ob > 0:
                opening_debit += ob
            elif ob < 0:
                opening_credit += abs(ob)

            if party_type == "client":
                for s in Sale.query.filter_by(client_name=n).all():
                    amt = round(float(s.total_amount() or 0.0), 2)
                    gsts = sorted({round(float(it.gst_percent or 0.0), 2) for it in s.items if float(it.gst_percent or 0.0) > 0})
                    if len(gsts) == 1:
                        g_val = gsts[0]
                    elif not gsts:
                        g_val = round(float(s.gst_percent or 0.0), 2)
                        if g_val <= 0:
                            tot_gst = float(s.cgst_amount or 0.0) + float(s.sgst_amount or 0.0) + float(s.igst_amount or 0.0)
                            sub_v = float(s.subtotal or 0.0)
                            if tot_gst > 0 and sub_v > 0:
                                g_val = round((tot_gst / sub_v) * 100.0)
                    else:
                        g_val = 0.0

                    if g_val > 0:
                        g_str = f"{int(g_val)}" if g_val == int(g_val) else f"{g_val}"
                        part_lbl = f"SALE {g_str}%"
                    else:
                        part_lbl = "SALE"
                    raw_txs.append({
                        "date": s.date,
                        "drcr": "Cr",
                        "particulars": part_lbl,
                        "vch_type": "Sales",
                        "vch_no": inv_no_by_sale.get(s.id, ""),
                        "debit": amt,
                        "credit": 0.0,
                        "sort_id": s.id,
                    })
                    for p in s.payments:
                        if p.collection_id:
                            continue
                        raw_txs.append({
                            "date": p.date,
                            "drcr": "Dr",
                            "particulars": "Union Bank of India C/A",
                            "vch_type": "Receipt",
                            "vch_no": str(p.id),
                            "debit": 0.0,
                            "credit": round(float(p.amount or 0.0), 2),
                            "sort_id": p.id,
                        })
                if c_rec:
                    for col in ClientCollection.query.filter_by(client_id=c_rec.id).all():
                        raw_txs.append({
                            "date": col.date,
                            "drcr": "Dr",
                            "particulars": "Union Bank of India C/A",
                            "vch_type": "Receipt",
                            "vch_no": str(col.id),
                            "debit": 0.0,
                            "credit": round(float(col.amount or 0.0), 2),
                            "sort_id": col.id,
                        })
            else:
                for p in Purchase.query.filter_by(vendor_name=n).all():
                    amt = round(float(p.total_amount() or 0.0), 2)
                    raw_txs.append({
                        "date": p.date,
                        "drcr": "Dr",
                        "particulars": "PURCHASE",
                        "vch_type": "Purchase",
                        "vch_no": str(p.id),
                        "debit": 0.0,
                        "credit": amt,
                        "sort_id": p.id,
                    })
                    for pp in p.payments:
                        if getattr(pp, "collection_id", None):
                            continue
                        raw_txs.append({
                            "date": pp.date,
                            "drcr": "Cr",
                            "particulars": "Union Bank of India C/A",
                            "vch_type": "Payment",
                            "vch_no": str(pp.id),
                            "debit": round(float(pp.amount or 0.0), 2),
                            "credit": 0.0,
                            "sort_id": pp.id,
                        })
                for vc in VendorCollection.query.filter_by(vendor_name=n).all():
                    raw_txs.append({
                        "date": vc.date,
                        "drcr": "Cr",
                        "particulars": "Union Bank of India C/A",
                        "vch_type": "Payment",
                        "vch_no": str(vc.id),
                        "debit": round(float(vc.amount or 0.0), 2),
                        "credit": 0.0,
                        "sort_id": vc.id,
                    })

        raw_txs.sort(key=lambda x: (x["date"] or date.min, x["sort_id"]))

        pre_debit = opening_debit
        pre_credit = opening_credit
        period_txs = []
        for t in raw_txs:
            d = t["date"]
            if d is None or d < from_date:
                pre_debit += t["debit"]
                pre_credit += t["credit"]
            elif from_date <= d <= to_date:
                period_txs.append(t)

        rows = []
        net_opening = round(pre_debit - pre_credit, 2)
        if abs(net_opening) > 0.005:
            rows.append({
                "date": from_date,
                "drcr": "Dr" if net_opening > 0 else "Cr",
                "particulars": "Opening Balance",
                "vch_type": "",
                "vch_no": "",
                "debit": net_opening if net_opening > 0 else 0.0,
                "credit": abs(net_opening) if net_opening < 0 else 0.0,
            })
        rows.extend(period_txs)

        total_debit = round(sum(r["debit"] for r in rows), 2)
        total_credit = round(sum(r["credit"] for r in rows), 2)
        diff = round(total_debit - total_credit, 2)
        closing_amount = abs(diff)
        closing_side = "Dr" if diff >= 0 else "Cr"
        balanced_total = round(max(total_debit, total_credit), 2)

        party_address = ""
        if client_obj:
            party_address = (getattr(client_obj, "billing_address", None) or getattr(client_obj, "address", None) or "").strip()

        return render_template(
            "ledger_export.html",
            profile=profile,
            party_type=party_type,
            name=display_name,
            raw_name=name,
            is_multi=is_multi,
            party_address=party_address,
            from_date=from_date,
            to_date=to_date,
            rows=rows,
            total_debit=total_debit,
            total_credit=total_credit,
            closing_amount=closing_amount,
            closing_side=closing_side,
            balanced_total=balanced_total,
            fmt_inr=format_indian_number,
        )

    @app.route("/ledger/combined/<path:name>")
    def combined_party_ledger(name):
        """Combined client + vendor ledger for parties that wear both hats."""
        name = name.strip()

        client_obj = Client.query.filter_by(name=name).first()
        transactions = []

        # ── CLIENT SIDE (sales = debit, receipts = credit) ──
        sales_total = 0
        sales_received = 0

        if client_obj:
            opening_bal = client_obj.opening_balance or 0.0
            if opening_bal != 0:
                transactions.append({
                    "date": None,
                    "desc": "Opening Balance (Client)",
                    "ref": "",
                    "debit": opening_bal if opening_bal > 0 else 0,
                    "credit": abs(opening_bal) if opening_bal < 0 else 0,
                    "side": "client",
                    "id_for_sort": -999999,
                })

        sales = Sale.query.filter_by(client_name=name).all()
        for s in sales:
            amt = s.total_amount()
            sales_total += amt
            bal = s.balance_due()
            status = "Paid" if bal <= 0 else ("Partial" if bal < amt else "Pending")
            transactions.append({
                "date": s.date,
                "desc": f"Sale Invoice #{s.id}",
                "ref": f"/sales/{s.id}/edit",
                "debit": amt,
                "credit": 0,
                "side": "sale",
                "payment_status": status,
                "sale_id": s.id,
                "id_for_sort": s.id,
            })
            for p in s.payments:
                if p.collection_id:
                    continue
                sales_received += p.amount
                transactions.append({
                    "date": p.date,
                    "desc": f"Receipt (Sale #{s.id})",
                    "ref": "",
                    "debit": 0,
                    "credit": p.amount,
                    "side": "receipt",
                    "id_for_sort": p.id,
                })
        if client_obj:
            for c in client_obj.collections:
                sales_received += c.amount
                inv_ids = [str(p.sale_id) for p in c.payments]
                desc = f"Bulk Receipt ({c.mode or 'N/A'})"
                if inv_ids:
                    desc += " - Inv: " + ", ".join(inv_ids)
                transactions.append({
                    "date": c.date,
                    "desc": desc,
                    "ref": "",
                    "debit": 0,
                    "credit": c.amount,
                    "side": "receipt",
                    "collection_id": c.id,
                    "id_for_sort": -c.id,
                })

        # ── VENDOR SIDE (purchases = credit, payments = debit) ──
        purchase_total = 0
        purchase_paid = 0

        purchases = Purchase.query.filter_by(vendor_name=name).all()
        for p_rec in purchases:
            cost = p_rec.total_cost()
            purchase_total += cost
            bal = p_rec.balance_due()
            status = "Paid" if bal <= 0 else ("Partial" if bal < cost else "Pending")
            transactions.append({
                "date": p_rec.date,
                "desc": f"Purchase Invoice #{p_rec.id}",
                "ref": f"/purchase/{p_rec.id}/edit",
                "debit": 0,
                "credit": cost,
                "side": "purchase",
                "payment_status": status,
                "purchase_id": p_rec.id,
                "id_for_sort": p_rec.id,
            })
            for pay in p_rec.payments:
                if pay.collection_id:
                    continue
                purchase_paid += pay.amount
                transactions.append({
                    "date": pay.date,
                    "desc": f"Payment Made (Purchase #{p_rec.id})",
                    "ref": "",
                    "debit": pay.amount,
                    "credit": 0,
                    "side": "payment",
                    "id_for_sort": pay.id,
                })

        vendor_collections = VendorCollection.query.filter_by(vendor_name=name).all()
        for vc in vendor_collections:
            purchase_paid += vc.amount
            inv_ids = [str(p.purchase_id) for p in vc.payments]
            desc = f"Bulk Payment ({vc.mode or 'N/A'})"
            if inv_ids:
                desc += " - Inv: " + ", ".join(inv_ids)
            transactions.append({
                "date": vc.date,
                "desc": desc,
                "ref": "",
                "debit": vc.amount,
                "credit": 0,
                "side": "payment",
                "vendor_collection_id": vc.id,
                "id_for_sort": -vc.id,
            })

        # ── Sort & running balance ──
        def sort_key(t):
            d = t["date"] or datetime(1900, 1, 1).date()
            return (d, t.get("id_for_sort", 0))

        transactions.sort(key=sort_key)

        # Apply Month Filter & Rolling Opening Balance
        month_filter = request.args.get("month")
        if month_filter:
            try:
                filter_yr, filter_mo = map(int, month_filter.split("-"))
                filter_start = date(filter_yr, filter_mo, 1)
            except Exception:
                filter_start = None
        else:
            filter_start = None

        if filter_start:
            pre_txs = []
            selected_txs = []
            for t in transactions:
                if t["date"] is None or t["date"] < filter_start:
                    pre_txs.append(t)
                elif t["date"].year == filter_yr and t["date"].month == filter_mo:
                    selected_txs.append(t)
            
            # Recalculate opening balance (Combined receivable net position)
            pre_debit = sum(t["debit"] for t in pre_txs)
            pre_credit = sum(t["credit"] for t in pre_txs)
            net_opening = pre_debit - pre_credit
            
            new_opening_tx = {
                "date": None,
                "desc": f"Opening Balance / Carry Forward (as of {filter_start.strftime('%d-%b-%Y')})",
                "ref": "",
                "debit": max(0.0, net_opening),
                "credit": max(0.0, -net_opening),
                "side": "client",
                "id_for_sort": -999999
            }
            transactions = [new_opening_tx] + selected_txs

        # Recalculate totals for selected transactions (excluding opening balance)
        sales_total = 0
        sales_received = 0
        purchase_total = 0
        purchase_paid = 0
        for t in transactions:
            if t["date"] is not None:
                side = t.get("side", "")
                if side == "sale":
                    sales_total += t["debit"]
                elif side == "receipt":
                    sales_received += t["credit"]
                elif side == "purchase":
                    purchase_total += t["credit"]
                elif side == "payment":
                    purchase_paid += t["debit"]

        running = 0
        for t in transactions:
            side = t.get("side", "")
            if side in ("sale", "receipt", "client"):
                running += t["debit"] - t["credit"]
            else:  # purchase, payment
                running -= t["credit"] - t["debit"]
            t["balance"] = round(running, 2)

        sales_balance = sales_total - sales_received         # what client owes us
        purchase_balance = purchase_total - purchase_paid    # what we owe vendor
        net_position = round(sales_balance - purchase_balance, 2)

        return render_template(
            "combined_ledger.html",
            name=name,
            transactions=transactions,
            sales_total=round(sales_total, 2),
            sales_received=round(sales_received, 2),
            sales_balance=round(sales_balance, 2),
            purchase_total=round(purchase_total, 2),
            purchase_paid=round(purchase_paid, 2),
            purchase_balance=round(purchase_balance, 2),
            net_position=net_position,
            client_obj=client_obj,
            has_sales=bool(sales),
            has_purchases=bool(purchases),
            month_filter=month_filter
        )

    @app.route("/reports/sales-outstanding")
    def sales_outstanding_report():

        sales = Sale.query.all()

        report = {}

        for s in sales:
            client = s.client_name

            if client not in report:
                report[client] = {
                    "total_sales": 0,
                    "total_received": 0,
                    "balance": 0
                }

            report[client]["total_sales"] += s.total_amount()
            report[client]["total_received"] += s.total_received()
            report[client]["balance"] += s.balance_due()

        return render_template(
            "sales_outstanding_report.html",
            report=report
        )

    # Sales - create/edit
    @app.route("/sales/new", methods=["GET", "POST"])
    @app.route("/sales/<int:sale_id>/edit", methods=["GET", "POST"])
    def sales_form(sale_id=None):

        sale = Sale.query.get(sale_id) if sale_id else None
        clients = Client.query.filter_by(is_active=True, is_client=True).order_by(Client.name.asc()).all()
        bottle_types = BottleType.query.order_by(BottleType.quantity_ltr.asc()).all()
        hcl_products = Product.query.order_by(Product.name).all()

        if request.method == "POST":
            try:
                date_val = _parse_date(request.form.get("date") or "")
                sale_type = (request.form.get("sale_type") or "bill").strip().lower()

                # -----------------------------
                # Client Handling
                # -----------------------------
                client_id = request.form.get("client_id")
                if client_id:
                    found = Client.query.get(int(client_id))
                    chosen_name = found.name if found else (request.form.get("client_name") or "").strip()
                else:
                    chosen_name = (request.form.get("client_name") or "").strip()

                if not chosen_name:
                    raise ValueError("Client is required")

                freight = _to_float(request.form.get("freight"), 0.0)
                new_is_black = (request.form.get("is_black") == "on") or (sale_type == "black_bill")

                # -----------------------------
                # Create or Update Sale
                # -----------------------------
                if not sale:
                    sale = Sale(
                        date=date_val,
                        client_name=chosen_name,
                        freight=freight,
                        sale_type=sale_type,
                        is_black=new_is_black
                    )
                    db.session.add(sale)
                    db.session.flush()
                else:
                    old_is_black = bool(sale.is_black) or (sale.sale_type == "black_bill")
                    sale.date = date_val
                    sale.client_name = chosen_name
                    sale.freight = freight
                    sale.sale_type = sale_type
                    sale.is_black = new_is_black
                    
                    # Reverse stock for old items
                    for old_item in sale.items:
                        if old_item.product_id:
                            prod = Product.query.get(old_item.product_id)
                            if prod:
                                prod.change_stock(old_item.quantity_kg)
                                adjust_batch_stock(old_item.product_id, old_item.cost_rate_per_kg or 0.0, old_item.quantity_kg)
                                sync_product_total_stock(old_item.product_id)
                                if not old_is_black:
                                    prod.change_white_stock(old_item.quantity_kg)

                    SaleItem.query.filter_by(sale_id=sale.id).delete()

                # =====================================================
                # CASH MODE (Bottle)
                # =====================================================
                if sale_type == "cash":

                    bt_ids = request.form.getlist("bottle_type_id[]")
                    batches_list = request.form.getlist("batches[]")
                    sp_overrides = request.form.getlist("sp_batch[]")
                    gst_percents_cash = request.form.getlist("gst_percent_cash[]")

                    total_batches = 0
                    any_added = False
                    total_gst_val = 0.0

                    for i in range(len(bt_ids)):

                        bt_id = (bt_ids[i] or "").strip()
                        if not bt_id:
                            continue

                        bt = BottleType.query.get(int(bt_id))
                        if not bt:
                            raise ValueError("Invalid bottle type selected")

                        num_batches = _to_int(
                            batches_list[i] if i < len(batches_list) else 0, 0
                        )

                        if num_batches <= 0:
                            continue

                        submitted_sp = sp_overrides[i] if i < len(sp_overrides) else ""
                        if submitted_sp and submitted_sp.strip():
                            try:
                                chosen_sp = float(submitted_sp)
                            except:
                                chosen_sp = bt.sp_per_batch()
                        else:
                            chosen_sp = bt.sp_per_batch()

                        item = SaleItem(
                            sale_id=sale.id,
                            bottle_type_id=bt.id,
                            quantity_kg=float(num_batches),
                            cost_rate_per_kg=float(bt.cp_per_batch()),
                            selling_rate_per_kg=float(chosen_sp),
                            gst_percent=_to_float(gst_percents_cash[i] if i < len(gst_percents_cash) else 0, 0.0)
                        )
                        total_gst_val += (item.selling_rate_per_kg * item.quantity_kg) * (item.gst_percent / 100.0)

                        db.session.add(item)
                        total_batches += num_batches
                        any_added = True

                    if not any_added:
                        raise ValueError("At least one bottle line is required")

                    sale.quantity_kg = total_batches

                # =====================================================
                # BILL MODE (Freeform)
                # =====================================================
                else:

                    quantities = request.form.getlist("quantity[]")
                    units = request.form.getlist("unit[]")
                    cost_rates = request.form.getlist("cost_rate[]")
                    sell_rates = request.form.getlist("sell_rate[]")
                    prod_ids_bill = request.form.getlist("product_id[]")
                    gst_percents_bill = request.form.getlist("gst_percent[]")

                    if not quantities:
                        raise ValueError("At least one line item is required")

                    total_qty = 0
                    total_gst_val = 0.0

                    for i in range(len(quantities)):
                        q_val = quantities[i]
                        u_val = units[i] if i < len(units) else "kg"
                        cr = cost_rates[i] if i < len(cost_rates) else 0.0
                        sr = sell_rates[i] if i < len(sell_rates) else 0.0
                        p_id = prod_ids_bill[i] if i < len(prod_ids_bill) else ""

                        qty_kg = to_kg(q_val or 0, u_val or "kg")
                        total_qty += qty_kg

                        item = SaleItem(
                            sale_id=sale.id,
                            quantity_kg=qty_kg,
                            cost_rate_per_kg=_to_float(cr, 0.0),
                            selling_rate_per_kg=_to_float(sr, 0.0),
                            product_id=int(p_id) if (p_id and p_id.strip()) else None,
                            gst_percent=_to_float(gst_percents_bill[i] if i < len(gst_percents_bill) else 0, 0.0)
                        )
                        total_gst_val += (item.selling_rate_per_kg * item.quantity_kg) * (item.gst_percent / 100.0)
                        db.session.add(item)
                        
                        # Decrement stock if product linked
                        if item.product_id:
                            prod = Product.query.get(item.product_id)
                            if prod:
                                prod.change_stock(-qty_kg)
                                adjust_batch_stock(item.product_id, item.cost_rate_per_kg or 0.0, -qty_kg)
                                sync_product_total_stock(item.product_id)
                                if not new_is_black:
                                    prod.change_white_stock(-qty_kg)

                    sale.quantity_kg = total_qty

                # =====================================================
                # GST + MISC LOGIC (PHASE 2)
                # =====================================================

                db.session.flush()
                db.session.expire(sale, ["items"])

                misc_amount = _to_float(request.form.get("misc_amount"), 0.0)
                subtotal = sale.total_sp()
                gst_amount = total_gst_val

                # Assuming intra-state sale (CGST + SGST)
                cgst = gst_amount / 2
                sgst = gst_amount / 2
                igst = 0

                grand_total = subtotal + gst_amount

                sale.gst_percent = 0.0 # Deprecated global field
                sale.subtotal = round(subtotal, 2)
                sale.cgst_amount = round(cgst, 2)
                sale.sgst_amount = round(sgst, 2)
                sale.igst_amount = round(igst, 2)
                sale.misc_amount = round(misc_amount, 2)
                sale.grand_total = round(grand_total, 2)

                created_memo = None
                appended_memo = None
                existing_linked_memo = None
                if sale.id:
                    linked_item = CashMemoItem.query.filter_by(sale_id=sale.id).first()
                    if linked_item:
                        existing_linked_memo = CashMemo.query.get(linked_item.memo_id)
                    if not existing_linked_memo:
                        existing_linked_memo = CashMemo.query.filter_by(linked_sale_id=sale.id).first()

                target_memo = None
                replace_sale_items = False
                if existing_linked_memo and not existing_linked_memo.is_settled:
                    target_memo = existing_linked_memo
                    target_memo.memo_date = sale.date
                    replace_sale_items = True
                elif request.form.get("create_cash_memo") == "on" and not existing_linked_memo:
                    open_memo = (
                        CashMemo.query.filter_by(customer_name=sale.client_name, is_settled=False)
                        .order_by(CashMemo.id.desc())
                        .first()
                    )
                    if open_memo:
                        target_memo = open_memo
                        target_memo.memo_date = sale.date
                        appended_memo = open_memo
                    else:
                        created_memo = CashMemo(
                            memo_no=None,
                            memo_date=sale.date,
                            customer_name=sale.client_name,
                            company_name="MAYA CHEMICALS",
                            mobile="8506807392",
                            linked_sale_id=sale.id,
                            is_settled=False,
                        )
                        db.session.add(created_memo)
                        db.session.flush()
                        target_memo = created_memo

                if target_memo:
                    if replace_sale_items:
                        deleted_n = CashMemoItem.query.filter_by(memo_id=target_memo.id, sale_id=sale.id).delete()
                        if deleted_n == 0 and target_memo.linked_sale_id == sale.id:
                            CashMemoItem.query.filter_by(memo_id=target_memo.id, sale_id=None).delete()
                    for sit in sale.items:
                        if sit.product:
                            part_name = sit.product.name
                        elif sit.bottle_type:
                            part_name = sit.bottle_type.label
                        else:
                            part_name = "Item"
                        q_v = float(sit.quantity_kg or 0.0)
                        r_v = float(sit.selling_rate_per_kg or 0.0)
                        amt_v = round(q_v * r_v, 2)
                        db.session.add(CashMemoItem(
                            memo_id=target_memo.id,
                            item_date=sale.date,
                            sale_id=sale.id,
                            particulars=part_name,
                            quantity=q_v,
                            rate=r_v,
                            amount=amt_v,
                        ))
                    misc_v = round(float(sale.misc_amount or 0.0), 2)
                    if misc_v > 0:
                        db.session.add(CashMemoItem(
                            memo_id=target_memo.id,
                            item_date=sale.date,
                            sale_id=sale.id,
                            particulars="Misc / Extra Charges",
                            quantity=1.0,
                            rate=misc_v,
                            amount=misc_v,
                        ))
                    db.session.flush()
                    all_memo_items = CashMemoItem.query.filter_by(memo_id=target_memo.id).all()
                    target_memo.grand_total = round(sum(float(x.amount or 0.0) for x in all_memo_items), 2)

                # -----------------------------
                commit_or_rollback()
                if appended_memo:
                    flash(f"Sale saved and appended to Open Cash Memo #{appended_memo.id}!", "success")
                elif created_memo:
                    flash(f"Sale saved and new Cash Memo #{created_memo.id} created!", "success")
                else:
                    flash("Saved successfully", "success")
                return redirect(url_for("sales_list"))

            except Exception as exc:
                db.session.rollback()
                flash(f"Error: {exc}", "danger")

        linked_cash_memo = None
        if sale:
            li = CashMemoItem.query.filter_by(sale_id=sale.id).first()
            if li:
                linked_cash_memo = CashMemo.query.get(li.memo_id)
            if not linked_cash_memo:
                linked_cash_memo = CashMemo.query.filter_by(linked_sale_id=sale.id).first()
        product_batches_by_id = {}
        for p in hcl_products:
            batches = [
                {"rate": round(b.rate or 0.0, 2), "qty": round(b.quantity_kg or 0.0, 2)}
                for b in sorted(p.batches, key=lambda x: (x.rate or 0.0))
                if (b.quantity_kg or 0.0) > 0
            ]
            product_batches_by_id[str(p.id)] = {
                "physical": round(p.current_stock_kg or 0.0, 2),
                "white": round(p.white_stock_kg or 0.0, 2),
                "valuation_rate": round(p.valuation_rate or 0.0, 2),
                "batches": batches,
            }
        return render_template(
            "sales_form.html",
            sale=sale,
            linked_cash_memo=linked_cash_memo,
            clients=clients,
            bottle_types=bottle_types,
            hcl_products=hcl_products,
            product_batches_by_id=product_batches_by_id,
            sale_type=sale.sale_type if sale else "bill",
            today_str=datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d"),
        )

    
    @app.route("/sales")
    def sales_list():
        q_raw = request.args.getlist("q")
        q_list = [v for v in q_raw if v.strip()]
        month_filter = request.args.get("month")

        query = Sale.query

        # Apply search filter
        if q_list:
            query = query.filter(
                Sale.client_name.in_(q_list)
            )

        # Apply month filter
        if month_filter:
            query = query.filter(db.func.strftime('%Y-%m', Sale.date) == month_filter)

        sales = query.order_by(
            Sale.date.desc(),
            Sale.id.desc()
        ).all()

        clients = Client.query.filter_by(is_active=True).order_by(Client.name).all()

        sales_page, pagination = paginate_items(sales)
        sale_ids_page = [s.id for s in sales_page]
        sale_cash_memos = {}
        if sale_ids_page:
            for cm in CashMemo.query.filter(CashMemo.linked_sale_id.in_(sale_ids_page)).all():
                sale_cash_memos[cm.linked_sale_id] = cm.id
            for cmi in CashMemoItem.query.filter(CashMemoItem.sale_id.in_(sale_ids_page)).all():
                sale_cash_memos[cmi.sale_id] = cmi.memo_id
        return render_template(
            "sales_list.html",
            rows=sales_page,
            sale_cash_memos=sale_cash_memos,
            pagination=pagination,
            q_list=q_list,
            clients=clients,
            month_filter=month_filter
        )

    @app.route("/sales/<int:sale_id>/delete", methods=["POST"])
    def sales_delete(sale_id):
        sale = Sale.query.get_or_404(sale_id)
        try:
            was_black = bool(sale.is_black) or (sale.sale_type == "black_bill")
            # Reverse stock
            for item in sale.items:
                if item.product_id:
                    prod = Product.query.get(item.product_id)
                    if prod:
                        prod.change_stock(item.quantity_kg)
                        adjust_batch_stock(item.product_id, item.cost_rate_per_kg or 0.0, item.quantity_kg)
                        sync_product_total_stock(item.product_id)
                        if not was_black:
                            prod.change_white_stock(item.quantity_kg)

            # Unlink any TaxInvoice referencing this deleted sale
            TaxInvoice.query.filter_by(linked_sale_id=sale.id).update({"linked_sale_id": None})

            db.session.delete(sale)
            commit_or_rollback()
            flash("Deleted", "info")
        except Exception as exc:
            flash(f"Error: {exc}", "danger")
        return redirect(url_for("sales_list"))

    @app.route("/purchases")
    def purchases():
        q_raw = request.args.getlist("q")
        q_list = [v for v in q_raw if v.strip()]
        month_filter = request.args.get("month")

        query = Purchase.query
        if q_list:
            # allow search by multiple vendor names
            query = query.filter(
                Purchase.vendor_name.in_(q_list)
            )
            
        if month_filter:
            query = query.filter(db.func.strftime('%Y-%m', Purchase.date) == month_filter)
            
        active_vendor_names = {c.name for c in Client.query.filter_by(is_active=True, is_vendor=True).all()}
        all_purchases = [p for p in query.order_by(Purchase.date.desc()).all() if p.vendor_name in active_vendor_names]
        clients = Client.query.filter_by(is_active=True).order_by(Client.name).all()
        purchases_page, pagination = paginate_items(all_purchases)
        p_ids_page = [p.id for p in purchases_page]
        purchase_bills_map = {}
        if p_ids_page:
            for pb in PurchaseBill.query.filter(PurchaseBill.linked_purchase_id.in_(p_ids_page)).all():
                purchase_bills_map[pb.linked_purchase_id] = pb.id
        return render_template("purchases.html", purchases=purchases_page, purchase_bills_map=purchase_bills_map, pagination=pagination, q_list=q_list, clients=clients, month_filter=month_filter)




    @app.route("/api/purchases/parse-bill", methods=["POST"])
    def api_parse_purchase_bill():
        """Extract purchase details from an uploaded PDF or photo using Gemini 2.5 Flash."""
        import base64
        import urllib.request
        import urllib.error
        import json as _json

        api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
        if not api_key:
            return jsonify({"ok": False, "error": "GEMINI_API_KEY is not configured on the server."}), 400

        f = request.files.get("bill_file")
        if not f or not f.filename:
            return jsonify({"ok": False, "error": "Please select a PDF or image file."}), 400

        raw_bytes = f.read()
        if not raw_bytes:
            return jsonify({"ok": False, "error": "Uploaded file is empty."}), 400
        if len(raw_bytes) > 10 * 1024 * 1024:
            return jsonify({"ok": False, "error": "File too large (max 10 MB)."}), 400

        mime = (f.mimetype or "").lower()
        fname = f.filename.lower()
        if not mime or mime == "application/octet-stream":
            if fname.endswith(".pdf"):
                mime = "application/pdf"
            elif fname.endswith(".png"):
                mime = "image/png"
            elif fname.endswith(".webp"):
                mime = "image/webp"
            else:
                mime = "image/jpeg"

        vendors = Client.query.filter_by(is_active=True).order_by(Client.name.asc()).all()
        products = Product.query.order_by(Product.name.asc()).all()
        vendors_list = [{"id": c.id, "name": c.name} for c in vendors]
        products_list = [{"id": p.id, "name": p.name} for p in products]

        prompt = (
            "You are an invoice parser for a chemical trading business in India (buyer is Maya Chemicals).\n"
            "Extract the PURCHASE details from this supplier tax invoice / bill.\n"
            f"Existing Vendors in our system: {_json.dumps(vendors_list)}\n"
            f"Existing Products in our system: {_json.dumps(products_list)}\n\n"
            "Return ONLY a JSON object with this exact schema:\n"
            "{\n"
            '  "date": "YYYY-MM-DD",\n'
            '  "vendor_id": integer or null (match Seller/Supplier against Existing Vendors if clearly same company),\n'
            '  "vendor_name": "Seller company name from bill",\n'
            '  "invoice_no": "Invoice number string or empty",\n'
            '  "freight": number (freight/transport charge if listed separately, else 0),\n'
            '  "gst_percent": number (overall GST rate like 0, 5, 12, 18, 28 — sum of CGST+SGST or IGST),\n'
            '  "items": [\n'
            '    {"product_id": integer or null (match against Existing Products if clearly same product), '
            '"description": "item name from bill", "quantity_kg": number, "rate_per_kg": number}\n'
            "  ]\n"
            "}\n"
            "Notes:\n"
            "- Include EVERY line item from the Description of Goods table (chemicals AND cans/drums/packaging/bottles/etc.).\n"
            "- If quantity is in MT / Ton, convert to kg (multiply by 1000) and divide rate by 1000; if in cans/pcs/nos, keep the number as-is.\n"
            "- Only ignore tax summary rows (CGST/SGST/IGST/Round Off) in items.\n"
        )

        payload = {
            "contents": [{
                "parts": [
                    {"text": prompt},
                    {"inline_data": {
                        "mime_type": mime,
                        "data": base64.b64encode(raw_bytes).decode("ascii"),
                    }},
                ]
            }],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.1,
            },
        }

        model_name = (os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
        req = urllib.request.Request(
            url,
            data=_json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = _json.loads(resp.read().decode("utf-8"))
            text_out = body["candidates"][0]["content"]["parts"][0]["text"]
            parsed = _json.loads(text_out)

            # Save the scanned PDF/photo immediately so saving the Purchase auto-creates the PurchaseBill for CA
            import uuid
            from werkzeug.utils import secure_filename
            orig = secure_filename(f.filename)
            ext = os.path.splitext(orig)[1].lower() or ".pdf"
            if ext not in (".pdf", ".jpg", ".jpeg", ".png", ".webp"):
                ext = ".pdf"
            stored_name = f"{uuid.uuid4().hex}{ext}"
            bills_dir = os.path.join(app.instance_path, "purchase_bills")
            os.makedirs(bills_dir, exist_ok=True)
            with open(os.path.join(bills_dir, stored_name), "wb") as out_f:
                out_f.write(raw_bytes)

            parsed["stored_filename"] = stored_name
            parsed["original_name"] = orig
            return jsonify({"ok": True, "data": parsed})
        except urllib.error.HTTPError as he:
            err_body = he.read().decode("utf-8", errors="ignore")[:300]
            return jsonify({"ok": False, "error": f"Gemini API error ({he.code}): {err_body}"}), 502
        except Exception as exc:
            return jsonify({"ok": False, "error": f"Failed to parse bill: {exc}"}), 500

    @app.route("/purchase/new", methods=["GET", "POST"])
    def new_purchase():

        clients = Client.query.filter_by(is_active=True, is_vendor=True).order_by(Client.name).all()
        products = Product.query.order_by(Product.name).all()

        if request.method == "POST":

            try:
                vendor_id = request.form.get("vendor_id")
                vendor_name = request.form.get("vendor_name")

                # If vendor selected from dropdown
                if vendor_id:
                    vendor = Client.query.get(vendor_id)
                    vendor_name = vendor.name if vendor else vendor_name

                if not vendor_name:
                    raise ValueError("Vendor name is required")

                date_str = request.form.get("date")
                freight = float(request.form.get("freight") or 0)
                gst_percent = float(request.form.get("gst_percent") or 0)

                purchase = Purchase(
                    vendor_name=vendor_name,
                    date=datetime.strptime(date_str, "%Y-%m-%d").date(),
                    freight=freight,
                    gst_percent=gst_percent
                )

                db.session.add(purchase)
                db.session.flush()   # generate purchase.id

                # -----------------------------
                # Save Line Items
                # -----------------------------
                qty_list = request.form.getlist("quantity[]")
                rate_list = request.form.getlist("rate[]")
                prod_id_list = request.form.getlist("product_id[]")

                subtotal = 0

                for i in range(min(len(qty_list), len(rate_list))):
                    q = qty_list[i]
                    r = rate_list[i]
                    p_id = prod_id_list[i] if i < len(prod_id_list) else ""

                    if q and r:
                        qty = float(q)
                        rate = float(r)
                        subtotal += qty * rate

                        item = PurchaseItem(
                            purchase_id=purchase.id,
                            quantity_kg=qty,
                            rate_per_kg=rate,
                            product_id=int(p_id) if (p_id and p_id.strip()) else None
                        )
                        db.session.add(item)
                        
                        # Increment stock if product linked (all purchases are white)
                        if item.product_id:
                            prod = Product.query.get(item.product_id)
                            if prod:
                                prod.change_stock(qty)
                                prod.change_white_stock(qty)
                                adjust_batch_stock(item.product_id, item.rate_per_kg or 0.0, qty)
                                sync_product_total_stock(item.product_id)

                # Add freight to subtotal
                subtotal += freight

                # -----------------------------
                # GST Calculation
                # -----------------------------
                gst_amount = subtotal * gst_percent / 100

                cgst = gst_amount / 2
                sgst = gst_amount / 2
                igst = 0  # assuming intra-state purchase

                grand_total = subtotal + gst_amount

                # -----------------------------
                # Save GST Fields
                # -----------------------------
                purchase.subtotal = round(subtotal, 2)
                purchase.cgst_amount = round(cgst, 2)
                purchase.sgst_amount = round(sgst, 2)
                purchase.igst_amount = round(igst, 2)
                purchase.grand_total = round(grand_total, 2)

                # Auto-create PurchaseBill in /invoices/purchases (CA portal) if a bill was scanned
                scanned_file = (request.form.get("scanned_bill_filename") or "").strip()
                if scanned_file:
                    db.session.add(PurchaseBill(
                        bill_date=purchase.date,
                        vendor_name=purchase.vendor_name,
                        invoice_no=(request.form.get("scanned_invoice_no") or "").strip() or None,
                        grand_total=purchase.grand_total,
                        filename=scanned_file,
                        original_name=(request.form.get("scanned_bill_orig_name") or "").strip() or scanned_file,
                        linked_purchase_id=purchase.id,
                        notes=f"Auto-added from Purchase #{purchase.id}",
                    ))

                db.session.commit()

                if scanned_file:
                    flash("Purchase created and Purchase Bill added to CA Portal (/invoices/purchases).", "success")
                else:
                    flash("Purchase created successfully", "success")
                return redirect(url_for("purchases"))

            except Exception as exc:
                db.session.rollback()
                flash(f"Error: {exc}", "danger")

        return render_template(
            "purchase_form.html",
            clients=clients,
            products=products,
            purchase=None,
            today_str=datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d"),
        )

    @app.route("/purchase/<int:purchase_id>/edit", methods=["GET", "POST"])
    def edit_purchase(purchase_id):

        purchase = Purchase.query.get_or_404(purchase_id)
        clients = Client.query.filter_by(is_active=True, is_vendor=True).order_by(Client.name).all()
        products = Product.query.order_by(Product.name).all()

        if request.method == "POST":

            try:
                vendor_id = request.form.get("vendor_id")
                vendor_name = request.form.get("vendor_name")

                if vendor_id:
                    vendor = Client.query.get(vendor_id)
                    vendor_name = vendor.name if vendor else vendor_name

                if not vendor_name:
                    raise ValueError("Vendor name is required")

                # -----------------------------
                # Basic Fields
                # -----------------------------
                purchase.vendor_name = vendor_name
                purchase.date = datetime.strptime(
                    request.form.get("date"), "%Y-%m-%d"
                ).date()

                purchase.freight = float(request.form.get("freight") or 0)
                purchase.gst_percent = float(request.form.get("gst_percent") or 0)

                # -----------------------------
                # Delete Old Line Items & Reverse Stock
                # -----------------------------
                for old_item in purchase.items:
                    if old_item.product_id:
                        prod = Product.query.get(old_item.product_id)
                        if prod:
                            prod.change_stock(-old_item.quantity_kg)
                            prod.change_white_stock(-old_item.quantity_kg)
                            adjust_batch_stock(old_item.product_id, old_item.rate_per_kg or 0.0, -old_item.quantity_kg)
                            sync_product_total_stock(old_item.product_id)

                PurchaseItem.query.filter_by(purchase_id=purchase.id).delete()

                qty_list = request.form.getlist("quantity[]")
                rate_list = request.form.getlist("rate[]")
                prod_id_list = request.form.getlist("product_id[]")

                subtotal = 0

                # -----------------------------
                # Re-add Line Items & Apply Stock
                # -----------------------------
                for i in range(min(len(qty_list), len(rate_list))):
                    q = qty_list[i]
                    r = rate_list[i]
                    p_id = prod_id_list[i] if i < len(prod_id_list) else ""

                    if q and r:
                        qty = float(q)
                        rate = float(r)
                        subtotal += qty * rate

                        new_item = PurchaseItem(
                            purchase_id=purchase.id,
                            quantity_kg=qty,
                            rate_per_kg=rate,
                            product_id=int(p_id) if (p_id and p_id.strip()) else None
                        )
                        db.session.add(new_item)
                        
                        if new_item.product_id:
                            prod = Product.query.get(new_item.product_id)
                            if prod:
                                prod.change_stock(qty)
                                prod.change_white_stock(qty)
                                adjust_batch_stock(new_item.product_id, new_item.rate_per_kg or 0.0, qty)
                                sync_product_total_stock(new_item.product_id)

                # Add freight
                subtotal += purchase.freight

                # -----------------------------
                # GST Calculation
                # -----------------------------
                gst_amount = subtotal * purchase.gst_percent / 100

                cgst = gst_amount / 2
                sgst = gst_amount / 2
                igst = 0  # assuming intra-state

                grand_total = subtotal + gst_amount

                # -----------------------------
                # Update GST Fields
                # -----------------------------
                purchase.subtotal = round(subtotal, 2)
                purchase.cgst_amount = round(cgst, 2)
                purchase.sgst_amount = round(sgst, 2)
                purchase.igst_amount = round(igst, 2)
                purchase.grand_total = round(grand_total, 2)

                db.session.commit()

                flash("Purchase updated successfully", "success")
                return redirect(url_for("purchases"))

            except Exception as exc:
                db.session.rollback()
                flash(f"Error: {exc}", "danger")

        return render_template(
            "purchase_form.html",
            purchase=purchase,
            clients=clients,
            products=products,
            today_str=datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d"),
        )


    @app.route("/purchase/<int:purchase_id>/delete", methods=["POST"])
    def delete_purchase(purchase_id):

        purchase = Purchase.query.get_or_404(purchase_id)

        # Reverse stock
        for item in purchase.items:
            if item.product_id:
                prod = Product.query.get(item.product_id)
                if prod:
                    prod.change_stock(-item.quantity_kg)
                    prod.change_white_stock(-item.quantity_kg)
                    adjust_batch_stock(item.product_id, item.rate_per_kg or 0.0, -item.quantity_kg)
                    sync_product_total_stock(item.product_id)

        db.session.delete(purchase)
        db.session.commit()

        flash("Purchase deleted successfully", "success")
        return redirect(url_for("purchases"))


    @app.route("/purchase/<int:purchase_id>/payment", methods=["GET","POST"])
    def add_payment(purchase_id):

        purchase = Purchase.query.get_or_404(purchase_id)

        if request.method == "POST":
            amount = float(request.form.get("amount"))
            date = datetime.strptime(
                request.form.get("date"), "%Y-%m-%d"
            ).date()

            mode = request.form.get("mode")
            notes = request.form.get("notes")

            payment = PurchasePayment(
                purchase_id=purchase.id,
                amount=amount,
                date=date,
                mode=mode,
                notes=notes
            )

            db.session.add(payment)
            db.session.commit()

            flash("Payment recorded", "success")
            return redirect(url_for("purchases"))

        return render_template(
            "purchase_payment_form.html",
            purchase=purchase
        )


    @app.route("/purchase/<int:purchase_id>/payments")
    def purchase_payments(purchase_id):

        purchase = Purchase.query.get_or_404(purchase_id)

        payments = PurchasePayment.query.filter_by(
            purchase_id=purchase.id
        ).order_by(PurchasePayment.date.desc()).all()

        return render_template(
            "purchase_payments.html",
            purchase=purchase,
            payments=payments
        )

    @app.route("/purchase/payment/<int:payment_id>/delete", methods=["POST"])
    def delete_purchase_payment(payment_id):
        payment = PurchasePayment.query.get_or_404(payment_id)
        purchase_id = payment.purchase_id
        try:
            db.session.delete(payment)
            db.session.commit()
            flash("Payment deleted", "info")
        except Exception as exc:
            db.session.rollback()
            flash(f"Error: {exc}", "danger")
        return redirect(url_for("purchase_payments", purchase_id=purchase_id))


    @app.route("/payments")
    def payments_list():

        status_filter = request.args.get("status", "pending")
        q_list = [v for v in request.args.getlist("q") if v.strip()]

        all_purchases = Purchase.query.order_by(Purchase.date.desc()).all()

        if status_filter == "paid":
            purchases = [p for p in all_purchases if p.payment_status() == "Paid"]
        elif status_filter == "unpaid":
            purchases = [p for p in all_purchases if p.payment_status() == "Unpaid"]
        elif status_filter == "partial":
            purchases = [p for p in all_purchases if p.payment_status() == "Partial"]
        else:
            purchases = [p for p in all_purchases if p.payment_status() in ["Unpaid", "Partial"]]

        if q_list:
            purchases = [p for p in purchases if p.vendor_name in q_list]

        clients = Client.query.filter_by(is_active=True).order_by(Client.name).all()

        purchases_page, pagination = paginate_items(purchases)
        return render_template(
            "payments_list.html",
            purchases=purchases_page,
            pagination=pagination,
            status_filter=status_filter,
            q_list=q_list,
            clients=clients
        )




    @app.route("/reports/vendor-dues")
    def vendor_dues_report():

        purchases = Purchase.query.all()

        report = {}

        for p in purchases:
            vendor = p.vendor_name

            if vendor not in report:
                report[vendor] = {
                    "total_purchase": 0,
                    "total_paid": 0,
                    "balance": 0
                }

            report[vendor]["total_purchase"] += p.total_cost()
            report[vendor]["total_paid"] += p.total_paid()
            report[vendor]["balance"] += p.balance_due()

        return render_template(
            "vendor_dues_report.html",
            report=report
        )


    @app.route("/outstanding-report")
    def outstanding_report():

        vendor_report = get_vendor_dues()
        client_report = get_sales_outstanding()

        return render_template(
            "outstanding_report.html",
            vendor_report=vendor_report,
            client_report=client_report
        )

    @app.route("/reports/payments-flow")
    def payments_flow_report():
        from collections import defaultdict

        raw_month = request.args.get("month")
        if raw_month is None:
            month_filter = datetime.now().strftime("%Y-%m")
        elif raw_month == "all" or raw_month.strip() == "":
            month_filter = ""
        else:
            month_filter = raw_month.strip()

        party_q = (request.args.get("q") or "").strip().lower()

        received_list = []
        sent_list = []

        # 1. SalePayments (not linked to a bulk ClientCollection)
        sale_payments = db.session.query(SalePayment, Sale).join(Sale, SalePayment.sale_id == Sale.id).filter(SalePayment.collection_id.is_(None)).all()
        for sp, sale in sale_payments:
            if month_filter and sp.date.strftime("%Y-%m") != month_filter:
                continue
            if party_q and party_q not in (sale.client_name or "").lower():
                continue
            received_list.append({
                "date": sp.date,
                "party": sale.client_name,
                "party_type": "client",
                "amount": round(sp.amount or 0.0, 2),
                "mode": sp.mode or "—",
                "notes": sp.notes or "",
                "ref_text": f"Sale #{sale.id}",
                "ref_url": url_for("sale_payments_detail", sale_id=sale.id)
            })

        # 2. ClientCollections (bulk / direct client receipts)
        client_collections = db.session.query(ClientCollection, Client).join(Client, ClientCollection.client_id == Client.id).all()
        for cc, client in client_collections:
            if month_filter and cc.date.strftime("%Y-%m") != month_filter:
                continue
            if party_q and party_q not in (client.name or "").lower():
                continue
            inv_ids = [str(p.sale_id) for p in cc.payments]
            ref_txt = f"Bulk Collection #{cc.id}" + (f" (Inv: {', '.join(inv_ids)})" if inv_ids else "")
            received_list.append({
                "date": cc.date,
                "party": client.name,
                "party_type": "client",
                "amount": round(cc.amount or 0.0, 2),
                "mode": cc.mode or "—",
                "notes": cc.notes or "",
                "ref_text": ref_txt,
                "ref_url": url_for("edit_client_collection", collection_id=cc.id)
            })

        # 3. PurchasePayments (not linked to a bulk VendorCollection)
        purchase_payments = db.session.query(PurchasePayment, Purchase).join(Purchase, PurchasePayment.purchase_id == Purchase.id).filter(PurchasePayment.collection_id.is_(None)).all()
        for pp, pur in purchase_payments:
            if month_filter and pp.date.strftime("%Y-%m") != month_filter:
                continue
            if party_q and party_q not in (pur.vendor_name or "").lower():
                continue
            sent_list.append({
                "date": pp.date,
                "party": pur.vendor_name,
                "party_type": "vendor",
                "amount": round(pp.amount or 0.0, 2),
                "mode": pp.mode or "—",
                "notes": pp.notes or "",
                "ref_text": f"Purchase #{pur.id}",
                "ref_url": url_for("purchase_payments", purchase_id=pur.id)
            })

        # 4. VendorCollections (bulk / direct vendor payments)
        vendor_collections = VendorCollection.query.all()
        for vc in vendor_collections:
            if month_filter and vc.date.strftime("%Y-%m") != month_filter:
                continue
            if party_q and party_q not in (vc.vendor_name or "").lower():
                continue
            inv_ids = [str(p.purchase_id) for p in vc.payments]
            ref_txt = f"Bulk Payment #{vc.id}" + (f" (Inv: {', '.join(inv_ids)})" if inv_ids else "")
            sent_list.append({
                "date": vc.date,
                "party": vc.vendor_name,
                "party_type": "vendor",
                "amount": round(vc.amount or 0.0, 2),
                "mode": vc.mode or "—",
                "notes": vc.notes or "",
                "ref_text": ref_txt,
                "ref_url": url_for("edit_vendor_collection", collection_id=vc.id)
            })

        received_list.sort(key=lambda x: x["date"], reverse=True)
        sent_list.sort(key=lambda x: x["date"], reverse=True)

        total_received = round(sum(r["amount"] for r in received_list), 2)
        total_sent = round(sum(s["amount"] for s in sent_list), 2)
        net_flow = round(total_received - total_sent, 2)

        # Party-wise summary
        party_map = defaultdict(lambda: {"received": 0.0, "sent": 0.0, "party_type": "client"})
        for r in received_list:
            party_map[r["party"]]["received"] = round(party_map[r["party"]]["received"] + r["amount"], 2)
            party_map[r["party"]]["party_type"] = "client"
        for s in sent_list:
            party_map[s["party"]]["sent"] = round(party_map[s["party"]]["sent"] + s["amount"], 2)
            if party_map[s["party"]]["received"] == 0:
                party_map[s["party"]]["party_type"] = "vendor"

        party_summary = []
        for p_name, vals in party_map.items():
            party_summary.append({
                "party": p_name,
                "party_type": vals["party_type"],
                "received": vals["received"],
                "sent": vals["sent"],
                "net": round(vals["received"] - vals["sent"], 2)
            })
        party_summary.sort(key=lambda x: (x["received"] + x["sent"]), reverse=True)

        return render_template(
            "payments_flow_report.html",
            received_list=received_list,
            sent_list=sent_list,
            party_summary=party_summary,
            total_received=total_received,
            total_sent=total_sent,
            net_flow=net_flow,
            month_filter=month_filter,
            party_q=request.args.get("q") or ""
        )

    @app.route("/reports/profitability")
    def party_profitability():
        sales = Sale.query.all()
        report = {}
        
        for s in sales:
            client = s.client_name
            if client not in report:
                report[client] = {
                    "revenue": 0,
                    "cost": 0,
                    "profit": 0,
                    "qty": 0
                }
            
            revenue = s.total_sp()
            # Loaded Cost = Item Cost + Freight + Misc
            cost = s.total_cp() + (s.freight or 0) + (s.misc_amount or 0)
            
            report[client]["revenue"] += revenue
            report[client]["cost"] += cost
            report[client]["profit"] += (revenue - cost)
            report[client]["qty"] += s.total_qty
            
        # Add margin percentage
        for client in report:
            rev = report[client]["revenue"]
            profit = report[client]["profit"]
            report[client]["margin_pct"] = (profit / rev * 100) if rev != 0 else 0

        # Sort by profit descending
        sorted_report = dict(sorted(report.items(), key=lambda x: x[1]['profit'], reverse=True))

        return render_template("party_profitability_report.html", report=sorted_report)

    @app.route("/reports/payment-aging")
    def payment_aging():
        from collections import defaultdict

        sales = Sale.query.order_by(Sale.date.desc(), Sale.id.desc()).all()
        clients_by_name = {c.name: c for c in Client.query.all()}
        collections_by_name = defaultdict(float)
        for col, cl in db.session.query(ClientCollection, Client).join(Client, ClientCollection.client_id == Client.id).all():
            collections_by_name[cl.name] += (col.amount or 0.0)

        sales_by_client = defaultdict(list)
        for s in sales:
            sales_by_client[s.client_name].append(s)

        healthy_days = max(1, _to_int(_get_app_setting("aging_healthy_days", "15"), 15))
        medium_days = max(healthy_days + 1, _to_int(_get_app_setting("aging_medium_days", "30"), 30))
        b_healthy = f"0-{healthy_days} Days"
        b_medium = f"{healthy_days + 1}-{medium_days} Days"
        b_high = f"{medium_days + 1}+ Days"

        today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        buckets = {
            b_healthy: {"amount": 0.0, "count": 0, "level": "healthy"},
            b_medium: {"amount": 0.0, "count": 0, "level": "medium"},
            b_high: {"amount": 0.0, "count": 0, "level": "high"}
        }
        detail_list = []

        for client_name, c_sales in sales_by_client.items():
            cl = clients_by_name.get(client_name)
            opening_bal = (cl.opening_balance or 0.0) if cl else 0.0
            total_sales_amt = sum((s.total_amount() or 0.0) for s in c_sales)
            # Only count standalone SalePayments; bulk ones (with collection_id) are already in total_col
            total_sale_pmts = sum(
                (p.amount or 0.0)
                for s in c_sales
                for p in s.payments
                if not p.collection_id
            )
            total_col = collections_by_name.get(client_name, 0.0)

            remaining_due = round(opening_bal + total_sales_amt - total_sale_pmts - total_col, 2)
            if remaining_due <= 0.01:
                continue

            # Only include bills that are not already marked Paid, capped by client's true remaining_due
            for s in c_sales:
                if remaining_due <= 0.01:
                    break
                bill_due = round(s.balance_due() or 0.0, 2)
                if bill_due <= 0.01:
                    continue
                alloc = round(min(remaining_due, bill_due), 2)
                remaining_due = round(remaining_due - alloc, 2)

                age = max(0, (today - s.date).days)
                if age <= healthy_days:
                    bucket = b_healthy
                elif age <= medium_days:
                    bucket = b_medium
                else:
                    bucket = b_high

                buckets[bucket]["amount"] += alloc
                buckets[bucket]["count"] += 1
                detail_list.append({
                    "id": s.id,
                    "date": s.date,
                    "client": client_name,
                    "balance": alloc,
                    "age": age,
                    "bucket": bucket
                })

        # Sort details by age descending
        detail_list.sort(key=lambda x: x['age'], reverse=True)
        total_outstanding = round(sum(b["amount"] for b in buckets.values()), 2)

        for b in buckets:
            amt = buckets[b]["amount"]
            buckets[b]["pct"] = (amt / total_outstanding * 100) if total_outstanding > 0 else 0

        return render_template("payment_aging_report.html",
                               buckets=buckets,
                               details=detail_list,
                               total_outstanding=total_outstanding,
                               healthy_days=healthy_days,
                               medium_days=medium_days)

    @app.route("/reports/payment-aging/settings", methods=["POST"])
    def payment_aging_settings():
        h_days = _to_int(request.form.get("healthy_days"), 15)
        m_days = _to_int(request.form.get("medium_days"), 30)
        if h_days < 1:
            flash("Healthy days must be at least 1.", "danger")
        elif m_days <= h_days:
            flash("Medium Risk days must be greater than Healthy days.", "danger")
        else:
            _set_app_setting("aging_healthy_days", str(h_days))
            _set_app_setting("aging_medium_days", str(m_days))
            db.session.commit()
            flash(f"Updated aging thresholds: Healthy 0–{h_days}d, Medium {h_days + 1}–{m_days}d, High {m_days + 1}+d.", "success")
        return redirect(url_for("payment_aging"))

    @app.route("/reports/expense-analysis")
    def expense_analysis():
        month_filter = request.args.get("month")
        if not month_filter:
            month_filter = datetime.now().strftime("%Y-%m")

        all_expenses = Expense.query.all()
        months = sorted(list(set(e.date.strftime("%Y-%m") for e in all_expenses)), reverse=True)
        if month_filter not in months:
            months.insert(0, month_filter)

        expenses = [e for e in all_expenses if e.date.strftime("%Y-%m") == month_filter]
        
        report = {}
        total_amount = 0.0
        given_total = 0.0
        not_given_total = 0.0
        given_count = 0
        not_given_count = 0
        
        for e in expenses:
            cat = e.category
            if cat not in report:
                report[cat] = {
                    "amount": 0.0,
                    "given_amount": 0.0,
                    "not_given_amount": 0.0,
                    "count": 0
                }
            
            amt = e.amount or 0.0
            report[cat]["amount"] += amt
            report[cat]["count"] += 1
            total_amount += amt
            if e.is_given:
                report[cat]["given_amount"] += amt
                given_total += amt
                given_count += 1
            else:
                report[cat]["not_given_amount"] += amt
                not_given_total += amt
                not_given_count += 1
            
        # Add percentages and format
        for cat in report:
            amt = report[cat]["amount"]
            report[cat]["pct"] = (amt / total_amount * 100) if total_amount > 0 else 0
            
        # Sort by amount descending
        sorted_report = dict(sorted(report.items(), key=lambda x: x[1]['amount'], reverse=True))

        return render_template("expense_analysis_report.html", 
                               report=sorted_report, 
                               total_amount=round(total_amount, 2),
                               given_total=round(given_total, 2),
                               not_given_total=round(not_given_total, 2),
                               given_count=given_count,
                               not_given_count=not_given_count,
                               total_count=len(expenses),
                               months=months,
                               selected_month=month_filter)

    @app.route("/employees", methods=["GET"])
    def employees_list():
        employees = Employee.query.order_by(Employee.name).all()
        current_ym = datetime.now().strftime("%Y-%m")
        
        # Calculate paid this month
        for emp in employees:
            paid = sum(e.amount for e in Expense.query.filter_by(employee_id=emp.id).all() if e.date.strftime("%Y-%m") == current_ym)
            emp.paid_this_month = paid
            emp.left_this_month = emp.monthly_salary - paid
            
        return render_template("employees.html", employees=employees, current_ym=current_ym)

    @app.route("/employees/add", methods=["POST"])
    def employees_add():
        name = request.form.get("name")
        salary = float(request.form.get("monthly_salary") or 0)
        if name:
            emp = Employee(name=name, monthly_salary=salary)
            db.session.add(emp)
            db.session.commit()
            flash(f"Employee {name} added", "success")
        return redirect(url_for("employees_list"))

    @app.route("/employees/<int:id>/edit", methods=["POST"])
    def employees_edit(id):
        emp = Employee.query.get_or_404(id)
        name = request.form.get("name")
        salary = float(request.form.get("monthly_salary") or 0)
        if name:
            emp.name = name
            emp.monthly_salary = salary
            db.session.commit()
            flash("Employee updated", "success")
        return redirect(url_for("employees_list"))

    @app.route("/employees/<int:id>/ledger")
    def employee_ledger(id):
        emp = Employee.query.get_or_404(id)
        month_filter = request.args.get("month")
        
        query = Expense.query.filter_by(employee_id=id)
        if month_filter:
            query = query.filter(db.func.strftime('%Y-%m', Expense.date) == month_filter)
            
        payments = query.order_by(Expense.date.desc(), Expense.id.desc()).all()
        
        # Calculate summary statistics
        total_paid = sum(p.amount for p in payments)
        current_ym = month_filter if month_filter else datetime.now().strftime("%Y-%m")
        
        if month_filter:
            paid_this_month = total_paid
        else:
            all_payments = Expense.query.filter_by(employee_id=id).all()
            paid_this_month = sum(p.amount for p in all_payments if p.date.strftime("%Y-%m") == current_ym)
            
        return render_template(
            "employee_ledger.html",
            employee=emp,
            payments=payments,
            total_paid=total_paid,
            paid_this_month=paid_this_month,
            current_ym=current_ym,
            month_filter=month_filter
        )

    @app.route("/expense-categories", methods=["GET", "POST"])
    def expense_categories():
        if request.method == "POST":
            name = request.form.get("name")
            if name:
                cat = ExpenseCategory(name=name)
                db.session.add(cat)
                db.session.commit()
                flash("Category added", "success")
            return redirect(url_for("expense_categories"))
        
        categories = ExpenseCategory.query.order_by(ExpenseCategory.name).all()
        return render_template("expense_categories.html", categories=categories)

    @app.route("/expense-categories/edit/<int:id>", methods=["POST"])
    def expense_categories_edit(id):
        cat = ExpenseCategory.query.get_or_404(id)
        name = request.form.get("name")
        if name and name != cat.name:
            old_name = cat.name
            cat.name = name
            
            # Update all references in Expenses and RecurringExpenses
            expenses = Expense.query.filter_by(category=old_name).all()
            for exp in expenses:
                exp.category = name
                
            recurring = RecurringExpense.query.filter_by(name=old_name).all()
            for rec in recurring:
                rec.name = name
                
            db.session.commit()
            flash("Category and all related records updated", "success")
        return redirect(url_for("expense_categories"))

    @app.route("/expense-categories/<int:id>/delete", methods=["POST"])
    def expense_categories_delete(id):
        cat = ExpenseCategory.query.get_or_404(id)
        db.session.delete(cat)
        db.session.commit()
        flash("Category deleted", "info")
        return redirect(url_for("expense_categories"))

    @app.route("/recurring-expenses", methods=["GET", "POST"])
    def recurring_expenses():
        if request.method == "POST":
            name = request.form.get("name")
            amount = float(request.form.get("amount") or 0)
            if name and amount > 0:
                item = RecurringExpense(name=name, amount=amount)
                db.session.add(item)
                db.session.commit()
                flash("Recurring expense added", "success")
            return redirect(url_for("recurring_expenses"))
        
        items = RecurringExpense.query.order_by(RecurringExpense.name).all()
        categories = ExpenseCategory.query.order_by(ExpenseCategory.name).all()
        return render_template("recurring_expenses.html", items=items, categories=categories)

    @app.route("/recurring-expenses/edit/<int:id>", methods=["POST"])
    def recurring_expenses_edit(id):
        item = RecurringExpense.query.get_or_404(id)
        name = request.form.get("name")
        amount = request.form.get("amount")
        if name and amount:
            item.name = name
            item.amount = float(amount)
            db.session.commit()
            flash("Recurring expense updated", "success")
        return redirect(url_for("recurring_expenses"))

    @app.route("/recurring-expenses/<int:id>/delete", methods=["POST"])
    def recurring_expenses_delete(id):
        item = RecurringExpense.query.get_or_404(id)
        db.session.delete(item)
        db.session.commit()
        flash("Recurring expense deleted", "info")
        return redirect(url_for("recurring_expenses"))

    # Products & Stock
    @app.route("/products", methods=["GET", "POST"])
    def products_list():
        if request.method == "POST":
            name = request.form.get("name")
            min_stock = float(request.form.get("min_stock") or 0)
            val_rate = float(request.form.get("valuation_rate") or 0)
            hsn_code = (request.form.get("hsn_code") or "").strip()
            gst_rate = _to_float(request.form.get("gst_rate"), 18.0)
            if name:
                p = Product(name=name, min_stock_kg=min_stock, valuation_rate=val_rate, hsn_code=hsn_code or None, gst_rate=gst_rate)
                db.session.add(p)
                db.session.commit()
                flash(f"Product {name} added", "success")
            return redirect(url_for("products_list"))
        
        products = Product.query.order_by(Product.name.asc()).all()
        return render_template("products_list.html", products=products)

    @app.route("/product/<int:id>/edit", methods=["POST"])
    def edit_product(id):
        p = Product.query.get_or_404(id)
        
        new_stock = float(request.form.get("current_stock") or 0)
        new_val_rate = float(request.form.get("valuation_rate") or 0)
        white_stock_raw = request.form.get("white_stock")
        
        p.name = request.form.get("name")
        p.hsn_code = (request.form.get("hsn_code") or "").strip() or None
        p.gst_rate = _to_float(request.form.get("gst_rate"), 18.0)
        p.min_stock_kg = float(request.form.get("min_stock") or 0)
        p.valuation_rate = new_val_rate
        if white_stock_raw is not None and white_stock_raw.strip() != "":
            p.white_stock_kg = round(float(white_stock_raw), 2)
        
        current_sum = sum(b.quantity_kg for b in p.batches)
        diff = new_stock - current_sum
        if diff != 0:
            adjust_batch_stock(p.id, new_val_rate, diff)
            
        sync_product_total_stock(p.id)
        db.session.commit()
        
        flash(f"Product {p.name} updated", "success")
        return redirect(url_for("products_list"))

    @app.route("/product/<int:id>/delete", methods=["POST"])
    def delete_product(id):
        p = Product.query.get_or_404(id)
        db.session.delete(p)
        db.session.commit()
        flash("Product deleted", "info")
        return redirect(url_for("products_list"))

    @app.route("/product/<int:id>/batch/override", methods=["POST"])
    def product_batch_override(id):
        p = Product.query.get_or_404(id)
        try:
            batch_ids = request.form.getlist("batch_id[]")
            quantities = request.form.getlist("quantity_kg[]")
            
            for i in range(min(len(batch_ids), len(quantities))):
                b_id = int(batch_ids[i])
                q_val = float(quantities[i] or 0.0)
                batch = ProductBatch.query.get(b_id)
                if batch and batch.product_id == id:
                    batch.quantity_kg = round(q_val, 2)
                    
            # Handle new custom batch
            new_rate_str = request.form.get("new_rate")
            new_qty_str = request.form.get("new_qty")
            if new_rate_str and new_rate_str.strip() and new_qty_str and new_qty_str.strip():
                rate_val = round(float(new_rate_str), 4)
                qty_val = round(float(new_qty_str), 2)
                existing = ProductBatch.query.filter_by(product_id=id, rate=rate_val).first()
                if existing:
                    existing.quantity_kg = qty_val
                else:
                    new_batch = ProductBatch(product_id=id, rate=rate_val, quantity_kg=qty_val)
                    db.session.add(new_batch)
                    
            sync_product_total_stock(id)
            db.session.commit()
            flash("Stock batches and overall stock updated successfully", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Error updating batches: {exc}", "danger")
            
        return redirect(url_for("product_stock_ledger", id=id))

    @app.route("/product/<int:id>/batch/<int:batch_id>/delete", methods=["POST"])
    def delete_product_batch(id, batch_id):
        p = Product.query.get_or_404(id)
        batch = ProductBatch.query.get_or_404(batch_id)
        if batch.product_id == id:
            db.session.delete(batch)
            sync_product_total_stock(id)
            db.session.commit()
            flash("Stock batch deleted successfully", "success")
        else:
            flash("Invalid batch request", "danger")
        return redirect(url_for("product_stock_ledger", id=id))

    @app.route("/product/<int:id>/wastage/add", methods=["POST"])
    def add_product_wastage(id):
        p = Product.query.get_or_404(id)
        try:
            date_str = request.form.get("date")
            wastage_date = _parse_date(date_str) if date_str else date.today()
            qty_kg = _to_float(request.form.get("quantity_kg"), 0.0)
            if qty_kg <= 0:
                raise ValueError("Wastage quantity must be greater than 0 kg")

            rate_str = request.form.get("rate_per_kg")
            if rate_str is not None and rate_str.strip() != "":
                rate_val = _to_float(rate_str, 0.0)
            else:
                rate_val = p.valuation_rate or 0.0

            notes = (request.form.get("notes") or "").strip() or None

            wastage = ProductWastage(
                product_id=p.id,
                date=wastage_date,
                quantity_kg=round(qty_kg, 2),
                rate_per_kg=round(rate_val, 4),
                notes=notes
            )
            db.session.add(wastage)

            p.change_stock(-qty_kg)
            adjust_batch_stock(p.id, rate_val, -qty_kg)
            sync_product_total_stock(p.id)

            db.session.commit()
            flash(f"Recorded {qty_kg} kg wastage for {p.name}", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Error recording wastage: {exc}", "danger")

        return redirect(url_for("product_stock_ledger", id=id))

    @app.route("/product/<int:id>/wastage/<int:wastage_id>/delete", methods=["POST"])
    def delete_product_wastage(id, wastage_id):
        p = Product.query.get_or_404(id)
        wastage = ProductWastage.query.get_or_404(wastage_id)
        if wastage.product_id == id:
            try:
                p.change_stock(wastage.quantity_kg)
                adjust_batch_stock(p.id, wastage.rate_per_kg or 0.0, wastage.quantity_kg)
                db.session.delete(wastage)
                sync_product_total_stock(p.id)
                db.session.commit()
                flash("Wastage entry deleted and stock restored", "info")
            except Exception as exc:
                db.session.rollback()
                flash(f"Error deleting wastage: {exc}", "danger")
        else:
            flash("Invalid wastage entry", "danger")
        return redirect(url_for("product_stock_ledger", id=id))

    @app.route("/product/<int:id>/ledger")
    def product_stock_ledger(id):
        p = Product.query.get_or_404(id)
        
        # 1. Fetch Purchase transactions
        purchases_query = db.session.query(PurchaseItem, Purchase).join(Purchase).filter(PurchaseItem.product_id == id).all()
        # 2. Fetch Sale transactions
        sales_query = db.session.query(SaleItem, Sale).join(Sale).filter(SaleItem.product_id == id).all()
        # 3. Fetch Wastage transactions
        wastages_query = ProductWastage.query.filter_by(product_id=id).all()
        
        # Apply Month Filter
        month_filter = request.args.get("month")
        if month_filter:
            try:
                filter_yr, filter_mo = map(int, month_filter.split("-"))
                filter_start = date(filter_yr, filter_mo, 1)
            except Exception:
                filter_start = None
        else:
            filter_start = None

        # Calculate lifetime totals
        lifetime_added = sum(item.quantity_kg or 0.0 for item, purchase in purchases_query)
        lifetime_sold = sum(item.quantity_kg or 0.0 for item, sale in sales_query)
        lifetime_wasted = sum(w.quantity_kg or 0.0 for w in wastages_query)
        lifetime_reduced = lifetime_sold + lifetime_wasted
        
        current_stock = p.current_stock_kg or 0.0
        lifetime_starting_stock = round(current_stock - lifetime_added + lifetime_reduced, 2)
        
        pre_added = 0.0
        pre_reduced = 0.0
        month_added = 0.0
        month_reduced = 0.0
        month_wasted = 0.0
        
        ledger_entries = []
        
        for item, purchase in purchases_query:
            qty = item.quantity_kg or 0.0
            if filter_start:
                if purchase.date < filter_start:
                    pre_added += qty
                    continue
                elif purchase.date.year != filter_yr or purchase.date.month != filter_mo:
                    continue
            
            month_added += qty
            ledger_entries.append({
                "date": purchase.date,
                "type": "Purchase",
                "party": purchase.vendor_name,
                "qty_change": qty,
                "cp": item.rate_per_kg or 0.0,
                "sp": None,
                "total_val": round(qty * (item.rate_per_kg or 0.0), 2),
                "ref_url": url_for("edit_purchase", purchase_id=purchase.id),
                "delete_url": None,
                "ref_text": f"Purchase #{purchase.id}"
            })
            
        for item, sale in sales_query:
            qty = item.quantity_kg or 0.0
            if filter_start:
                if sale.date < filter_start:
                    pre_reduced += qty
                    continue
                elif sale.date.year != filter_yr or sale.date.month != filter_mo:
                    continue
            
            month_reduced += qty
            ledger_entries.append({
                "date": sale.date,
                "type": "Sale",
                "party": sale.client_name,
                "qty_change": -qty,
                "cp": item.cost_rate_per_kg or 0.0,
                "sp": item.selling_rate_per_kg or 0.0,
                "total_val": round(qty * (item.selling_rate_per_kg or 0.0), 2),
                "ref_url": url_for("sales_form", sale_id=sale.id),
                "delete_url": None,
                "ref_text": f"Sale #{sale.id}"
            })

        for w in wastages_query:
            qty = w.quantity_kg or 0.0
            if filter_start:
                if w.date < filter_start:
                    pre_reduced += qty
                    continue
                elif w.date.year != filter_yr or w.date.month != filter_mo:
                    continue

            month_wasted += qty
            month_reduced += qty
            ledger_entries.append({
                "date": w.date,
                "type": "Wastage",
                "party": w.notes or "Stock Wastage",
                "qty_change": -qty,
                "cp": w.rate_per_kg or 0.0,
                "sp": None,
                "total_val": round(qty * (w.rate_per_kg or 0.0), 2),
                "ref_url": None,
                "delete_url": url_for("delete_product_wastage", id=p.id, wastage_id=w.id),
                "ref_text": f"Wastage #{w.id}"
            })
            
        # Sort chronologically
        ledger_entries.sort(key=lambda x: (x["date"], 0 if x["type"] == "Purchase" else 1))
        
        # Calculate starting stock for the filtered period
        if filter_start:
            starting_stock = round(lifetime_starting_stock + pre_added - pre_reduced, 2)
        else:
            starting_stock = lifetime_starting_stock
            
        running_bal = starting_stock
        for entry in ledger_entries:
            running_bal = round(running_bal + entry["qty_change"], 2)
            entry["running_bal"] = running_bal
            
        # Prepend starting balance baseline entry
        if filter_start or starting_stock != 0:
            earliest_date = filter_start if filter_start else min((e["date"] for e in ledger_entries), default=None)
            baseline_entry = {
                "date": earliest_date,
                "type": "Opening / Adjustment",
                "party": "Carry Forward / Baseline" if filter_start else "Manual stock setting",
                "qty_change": starting_stock,
                "cp": p.valuation_rate or 0.0,
                "sp": None,
                "total_val": round(starting_stock * (p.valuation_rate or 0.0), 2),
                "ref_url": None,
                "delete_url": None,
                "ref_text": "System Baseline",
                "running_bal": starting_stock
            }
            ledger_entries.insert(0, baseline_entry)
            
        ledger_entries.reverse()
        
        display_stock = running_bal
        estimated_valuation = round(display_stock * (p.valuation_rate or 0.0), 2)
        
        # Fetch batches from the database
        db_batches = ProductBatch.query.filter_by(product_id=id).order_by(ProductBatch.rate.desc()).all()
        breakdown = []
        for batch in db_batches:
            breakdown.append({
                "id": batch.id,
                "remaining_qty": batch.quantity_kg,
                "rate": batch.rate,
                "total_val": round(batch.quantity_kg * batch.rate, 2)
            })
            
        # Compute transaction history for each batch based on price rate matching
        from collections import defaultdict
        batch_histories = defaultdict(list)
        for batch in db_batches:
            r_val = round(batch.rate, 4)
            # Additions
            for item, purchase in purchases_query:
                if round(item.rate_per_kg or 0.0, 4) == r_val:
                    batch_histories[batch.id].append({
                        "date": purchase.date,
                        "type": "Purchase",
                        "party": purchase.vendor_name,
                        "qty_change": item.quantity_kg or 0.0,
                        "ref_url": url_for("edit_purchase", purchase_id=purchase.id),
                        "delete_url": None,
                        "ref_text": f"Purchase #{purchase.id}"
                    })
            # Reductions (Sales)
            for item, sale in sales_query:
                if round(item.cost_rate_per_kg or 0.0, 4) == r_val:
                    batch_histories[batch.id].append({
                        "date": sale.date,
                        "type": "Sale",
                        "party": sale.client_name,
                        "qty_change": -(item.quantity_kg or 0.0),
                        "ref_url": url_for("sales_form", sale_id=sale.id),
                        "delete_url": None,
                        "ref_text": f"Sale #{sale.id}"
                    })
            # Reductions (Wastage)
            for w in wastages_query:
                if round(w.rate_per_kg or 0.0, 4) == r_val:
                    batch_histories[batch.id].append({
                        "date": w.date,
                        "type": "Wastage",
                        "party": w.notes or "Stock Wastage",
                        "qty_change": -(w.quantity_kg or 0.0),
                        "ref_url": None,
                        "delete_url": url_for("delete_product_wastage", id=p.id, wastage_id=w.id),
                        "ref_text": f"Wastage #{w.id}"
                    })
            # Sort newest transactions first
            batch_histories[batch.id].sort(key=lambda x: x["date"], reverse=True)
            
        display_stock = running_bal if filter_start else p.current_stock_kg
        estimated_valuation = sum(b["total_val"] for b in breakdown)

        return render_template(
            "product_ledger.html",
            product=p,
            ledger_entries=ledger_entries,
            total_added=round(month_added, 2),
            total_reduced=round(month_reduced, 2),
            total_wasted=round(month_wasted, 2),
            estimated_valuation=estimated_valuation,
            stock_breakdown=breakdown,
            display_stock=display_stock,
            month_filter=month_filter,
            batch_histories=batch_histories,
            today_str=date.today().isoformat()
        )

    @app.route("/reports/stock")
    def stock_report():
        products = Product.query.all()
        return render_template("stock_report.html", products=products)

    @app.route("/reports/white-black-stock")
    def white_black_stock_report():
        today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        month_filter = (request.args.get("month") or "").strip() or today_ist.strftime("%Y-%m")
        try:
            yr, mo = map(int, month_filter.split("-"))
            month_start = date(yr, mo, 1)
        except Exception:
            yr, mo = today_ist.year, today_ist.month
            month_filter = f"{yr:04d}-{mo:02d}"
            month_start = date(yr, mo, 1)

        if mo == 12:
            next_month_start = date(yr + 1, 1, 1)
        else:
            next_month_start = date(yr, mo + 1, 1)

        products = Product.query.order_by(Product.name.asc()).all()

        # Fetch all purchases, sales, and wastages from month_start onward in bulk
        purchases_ge = db.session.query(PurchaseItem, Purchase).join(Purchase).filter(Purchase.date >= month_start).all()
        sales_ge = db.session.query(SaleItem, Sale).join(Sale).filter(Sale.date >= month_start).all()
        wastages_ge = ProductWastage.query.filter(ProductWastage.date >= month_start).all()

        from collections import defaultdict
        p_month_pur = defaultdict(float)
        p_from_pur = defaultdict(float)
        p_after_pur = defaultdict(float)

        for item, pur in purchases_ge:
            if not item.product_id:
                continue
            qty = item.quantity_kg or 0.0
            p_from_pur[item.product_id] += qty
            if pur.date < next_month_start:
                p_month_pur[item.product_id] += qty
            else:
                p_after_pur[item.product_id] += qty

        p_month_white = defaultdict(float)
        p_from_white = defaultdict(float)
        p_after_white = defaultdict(float)
        p_month_black = defaultdict(float)
        p_after_black = defaultdict(float)

        month_black_sales_details = []
        month_black_sale_ids = set()

        for item, sale in sales_ge:
            is_blk = bool(sale.is_black) or (sale.sale_type == "black_bill")
            qty = item.quantity_kg or 0.0
            in_month = sale.date < next_month_start

            if item.product_id:
                if is_blk:
                    if in_month:
                        p_month_black[item.product_id] += qty
                    else:
                        p_after_black[item.product_id] += qty
                else:
                    p_from_white[item.product_id] += qty
                    if in_month:
                        p_month_white[item.product_id] += qty
                    else:
                        p_after_white[item.product_id] += qty

            if is_blk and in_month and sale.id not in month_black_sale_ids:
                month_black_sale_ids.add(sale.id)
                month_black_sales_details.append(sale)

        month_black_sales_details.sort(key=lambda s: (s.date, s.id), reverse=True)

        p_month_waste = defaultdict(float)
        p_after_waste = defaultdict(float)
        for w in wastages_ge:
            qty = w.quantity_kg or 0.0
            if w.date < next_month_start:
                p_month_waste[w.product_id] += qty
            else:
                p_after_waste[w.product_id] += qty

        rows = []
        # White Book Adjustments (popup): move white_stock_kg only. Old black quick entries are ignored.
        q_from_add = defaultdict(float)
        q_from_reduce = defaultdict(float)
        q_month_add = defaultdict(float)
        q_month_reduce = defaultdict(float)
        quick_entries_month = []
        for q in QuickSaleEntry.query.filter(QuickSaleEntry.date >= month_start, QuickSaleEntry.is_black == False).all():
            qty = q.quantity_kg or 0.0
            in_month = q.date < next_month_start
            if q.is_add:
                q_from_add[q.product_id] += qty
                if in_month:
                    q_month_add[q.product_id] += qty
            else:
                q_from_reduce[q.product_id] += qty
                if in_month:
                    q_month_reduce[q.product_id] += qty
            if in_month:
                quick_entries_month.append(q)
        quick_entries_month.sort(key=lambda q: (q.date, q.id), reverse=True)

        totals = {
            "white_opening": 0.0,
            "purchases": 0.0,
            "white_sales": 0.0,
            "adjustment": 0.0,
            "white_closing": 0.0,
            "black_sales": 0.0,
            "wastage": 0.0,
            "post_black_closing": 0.0,
            "physical_closing": 0.0,
            "gap": 0.0,
        }

        for p in products:
            pid = p.id
            cur_white = p.white_stock_kg or 0.0
            cur_phys = p.current_stock_kg or 0.0

            m_pur = round(p_month_pur[pid], 2)
            m_white = round(p_month_white[pid], 2)
            m_adj = round(q_month_add[pid] - q_month_reduce[pid], 2)
            m_black = round(p_month_black[pid], 2)
            m_waste = round(p_month_waste[pid], 2)

            white_opening = round(
                cur_white - p_from_pur[pid] - q_from_add[pid] + p_from_white[pid] + q_from_reduce[pid], 2
            )
            white_closing = round(white_opening + m_pur - m_white + m_adj, 2)
            post_black_closing = round(white_closing - m_black, 2)
            physical_closing = round(
                cur_phys - p_after_pur[pid] + p_after_white[pid] + p_after_black[pid] + p_after_waste[pid],
                2
            )
            gap = round(white_closing - physical_closing, 2)

            rows.append({
                "product": p,
                "white_opening": white_opening,
                "purchases": m_pur,
                "white_sales": m_white,
                "adjustment": m_adj,
                "white_closing": white_closing,
                "black_sales": m_black,
                "wastage": m_waste,
                "post_black_closing": post_black_closing,
                "physical_closing": physical_closing,
                "gap": gap,
            })

            totals["white_opening"] += white_opening
            totals["purchases"] += m_pur
            totals["white_sales"] += m_white
            totals["adjustment"] += m_adj
            totals["white_closing"] += white_closing
            totals["black_sales"] += m_black
            totals["wastage"] += m_waste
            totals["post_black_closing"] += post_black_closing
            totals["physical_closing"] += physical_closing
            totals["gap"] += gap

        for k in totals:
            totals[k] = round(totals[k], 2)

        month_label = month_start.strftime("%B %Y")

        return render_template(
            "white_black_stock.html",
            rows=rows,
            totals=totals,
            month_filter=month_filter,
            month_label=month_label,
            black_sales_list=month_black_sales_details,
            quick_entries=quick_entries_month,
            today_str=today_ist.strftime("%Y-%m-%d")
        )

    @app.route("/reports/white-black-stock/quick-black-sale", methods=["POST"])
    def white_black_quick_black_sale():
        month_filter = (request.form.get("month") or "").strip()
        try:
            product = Product.query.get(_to_int(request.form.get("product_id"), 0))
            qty = _to_float(request.form.get("quantity_kg"), 0.0)
            date_val = _parse_date(request.form.get("date") or "")
            note = (request.form.get("note") or "").strip()[:300]
            direction = "add" if (request.form.get("direction") or "").strip().lower() == "add" else "reduce"
            if not product:
                raise ValueError("Product is required")
            if qty <= 0:
                raise ValueError("Quantity must be greater than 0")

            db.session.add(QuickSaleEntry(
                date=date_val,
                product_id=product.id,
                client_name="",
                note=note,
                direction=direction,
                quantity_kg=qty,
                is_black=False,
            ))
            # White book only; physical stock, sales and ledgers untouched
            product.change_white_stock(qty if direction == "add" else -qty)
            db.session.commit()
            sign = "+" if direction == "add" else "−"
            flash(f"White book adjustment saved: {product.name} {sign}{qty:.2f} kg. Physical stock untouched.", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Error saving adjustment: {exc}", "danger")
        return redirect(url_for("white_black_stock_report", month=month_filter))

    @app.route("/reports/white-black-stock/quick-entry/<int:entry_id>/delete", methods=["POST"])
    def white_black_quick_entry_delete(entry_id):
        month_filter = (request.form.get("month") or "").strip()
        entry = QuickSaleEntry.query.get_or_404(entry_id)
        if not entry.is_black and entry.product:
            qty = entry.quantity_kg or 0.0
            entry.product.change_white_stock(-qty if entry.is_add else qty)  # reverse effect on white book
        db.session.delete(entry)
        db.session.commit()
        flash("Adjustment deleted.", "success")
        return redirect(url_for("white_black_stock_report", month=month_filter))

    @app.route("/reports/white-black-stock/override", methods=["POST"])
    def white_black_stock_override():
        month_filter = (request.form.get("month") or "").strip()
        product_id = _to_int(request.form.get("product_id"), 0)
        desired_opening_str = (request.form.get("white_opening") or "").strip()

        p = Product.query.get_or_404(product_id)
        try:
            yr, mo = map(int, month_filter.split("-"))
            month_start = date(yr, mo, 1)
            desired_opening = float(desired_opening_str)

            purchases_from = sum(
                (item.quantity_kg or 0.0)
                for item, _ in db.session.query(PurchaseItem, Purchase)
                .join(Purchase)
                .filter(PurchaseItem.product_id == p.id, Purchase.date >= month_start)
                .all()
            )
            white_sales_from = sum(
                (item.quantity_kg or 0.0)
                for item, s in db.session.query(SaleItem, Sale)
                .join(Sale)
                .filter(SaleItem.product_id == p.id, Sale.date >= month_start)
                .all()
                if not (bool(s.is_black) or s.sale_type == "black_bill")
            )
            quick_net_from = sum(
                ((q.quantity_kg or 0.0) if q.is_add else -(q.quantity_kg or 0.0))
                for q in QuickSaleEntry.query.filter(
                    QuickSaleEntry.product_id == p.id,
                    QuickSaleEntry.date >= month_start,
                    QuickSaleEntry.is_black == False,
                ).all()
            )

            # Only adjusts white_stock_kg; never touches current_stock_kg or sales/purchases
            p.white_stock_kg = round(desired_opening + purchases_from - white_sales_from + quick_net_from, 2)
            db.session.commit()
            flash(f"Updated White Opening Stock for {p.name} ({month_filter}) to {desired_opening:.1f} kg (physical stock untouched).", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Error updating white stock: {exc}", "danger")

        return redirect(url_for("white_black_stock_report", month=month_filter))

    @app.route("/reports/black-bill")
    def black_bill_report():
        # Fetch all sales with black_bill type
        black_sales = Sale.query.filter_by(sale_type="black_bill").order_by(Sale.date.desc(), Sale.id.desc()).all()

        # Aggregate total quantities and amounts per product
        from collections import defaultdict
        product_map = {}
        for p in Product.query.all():
            product_map[p.id] = p

        product_aggr = defaultdict(lambda: {"total_qty": 0.0, "total_amount": 0.0, "sale_count": 0, "product_id": None, "current_stock": None, "product_name": ""})

        overall_total_qty = 0.0
        overall_total_amount = 0.0

        for sale in black_sales:
            for item in sale.items:
                p_id = item.product_id
                qty = item.quantity_kg or 0.0
                rate = item.selling_rate_per_kg or 0.0
                amt = qty * rate

                if p_id and p_id in product_map:
                    p = product_map[p_id]
                    key = f"prod_{p_id}"
                    product_aggr[key]["product_id"] = p.id
                    product_aggr[key]["product_name"] = p.name
                    product_aggr[key]["current_stock"] = p.current_stock_kg
                elif item.bottle_type_id:
                    bt = BottleType.query.get(item.bottle_type_id)
                    key = f"bt_{item.bottle_type_id}"
                    product_aggr[key]["product_id"] = None
                    product_aggr[key]["product_name"] = bt.label if bt else f"Bottle #{item.bottle_type_id}"
                    product_aggr[key]["current_stock"] = None
                else:
                    key = "unlinked"
                    product_aggr[key]["product_id"] = None
                    product_aggr[key]["product_name"] = "Other / Unlinked"
                    product_aggr[key]["current_stock"] = None

                product_aggr[key]["total_qty"] += qty
                product_aggr[key]["total_amount"] += amt
                product_aggr[key]["sale_count"] += 1

                overall_total_qty += qty
                overall_total_amount += amt

        # Sort products by total quantity descending
        product_summaries = sorted(product_aggr.values(), key=lambda x: x["total_qty"], reverse=True)

        return render_template(
            "black_bill_report.html",
            product_summaries=product_summaries,
            recent_sales=black_sales,
            overall_total_qty=round(overall_total_qty, 2),
            overall_total_amount=round(overall_total_amount, 2)
        )

    @app.route("/reports/monthly-performance")
    def monthly_performance_report():
        monthly_raw = db.session.execute(
            text("""
            SELECT ym,
                ROUND(SUM(qty_kg),2) qty_kg,
                ROUND(SUM(sp),2) sp,
                ROUND(SUM(cp),2) cp,
                ROUND(SUM(freight),2) freight
            FROM (
                SELECT
                    strftime('%Y-%m', sale.date) ym,
                    sale.id,
                    SUM(sale_item.quantity_kg) qty_kg,
                    SUM(sale_item.selling_rate_per_kg * sale_item.quantity_kg) sp,
                    SUM(sale_item.cost_rate_per_kg * sale_item.quantity_kg) cp,
                    COALESCE(sale.freight,0) freight
                FROM sale
                JOIN sale_item ON sale_item.sale_id = sale.id
                GROUP BY sale.id
            ) per_sale
            GROUP BY ym
            ORDER BY ym DESC
            """)
        ).mappings().all()

        given_expense_monthly = dict(
            db.session.query(
                func.strftime('%Y-%m', Expense.date),
                func.sum(Expense.amount)
            )
            .filter(Expense.is_given == True)
            .group_by(func.strftime('%Y-%m', Expense.date))
            .all()
        )

        not_given_expense_monthly = dict(
            db.session.query(
                func.strftime('%Y-%m', Expense.date),
                func.sum(Expense.amount)
            )
            .filter(Expense.is_given == False)
            .group_by(func.strftime('%Y-%m', Expense.date))
            .all()
        )

        water_rows = (
            db.session.query(
                func.strftime('%Y-%m', Sale.date).label('ym'),
                func.sum(SaleItem.quantity_kg * SaleItem.selling_rate_per_kg).label('profit'),
                func.sum(SaleItem.quantity_kg).label('qty'),
            )
            .join(Sale, SaleItem.sale_id == Sale.id)
            .join(Product, SaleItem.product_id == Product.id)
            .filter(func.lower(Product.name).contains('water'))
            .group_by(func.strftime('%Y-%m', Sale.date))
            .all()
        )
        water_profit_monthly = {r.ym: round(float(r.profit or 0), 2) for r in water_rows}

        monthly = []
        for m in monthly_raw:
            ym = m["ym"]
            qty = float(m["qty_kg"] or 0)
            sp = float(m["sp"] or 0)
            cp = float(m["cp"] or 0)
            freight = float(m["freight"] or 0)
            expense = float(given_expense_monthly.get(ym, 0) or 0)
            not_yet_given = float(not_given_expense_monthly.get(ym, 0) or 0)
            water_profit = water_profit_monthly.get(ym, 0.0)

            gross_pl = sp - (cp + freight)
            net_pl = gross_pl - (expense + not_yet_given)

            monthly.insert(0, {
                "ym": ym,
                "qty_kg": qty,
                "sp": sp,
                "cp": cp,
                "freight": freight,
                "gross_pl": round(gross_pl, 2),
                "profit_per_kg": round(gross_pl / qty, 2) if qty > 0 else 0.0,
                "water_profit": water_profit,
                "expense": round(expense, 2),
                "not_yet_given": round(not_yet_given, 2),
                "pl": round(net_pl, 2)
            })

        total_qty = sum(m["qty_kg"] for m in monthly)
        total_sp = sum(m["sp"] for m in monthly)
        total_cp = sum(m["cp"] for m in monthly)
        total_freight = sum(m["freight"] for m in monthly)
        total_gross_pl = sum(m["gross_pl"] for m in monthly)
        total_expense = sum(m["expense"] for m in monthly)
        total_not_yet_given = sum(m["not_yet_given"] for m in monthly)
        total_pl = sum(m["pl"] for m in monthly)

        totals = {
            "qty_kg": round(total_qty, 2),
            "sp": round(total_sp, 2),
            "cp": round(total_cp, 2),
            "freight": round(total_freight, 2),
            "gross_pl": round(total_gross_pl, 2),
            "profit_per_kg": round(total_gross_pl / total_qty, 2) if total_qty > 0 else 0.0,
            "water_profit": round(sum(m["water_profit"] for m in monthly), 2),
            "expense": round(total_expense, 2),
            "not_yet_given": round(total_not_yet_given, 2),
            "pl": round(total_pl, 2)
        }

        total_receivable = round(sum(s.balance_due() for s in Sale.query.all()), 2)
        total_payable = round(sum(p.balance_due() for p in Purchase.query.all()), 2)
        stock_value = round(sum(p.current_stock_kg * p.valuation_rate for p in Product.query.all()), 2)
        
        bank_balance_setting = AppSetting.query.filter_by(key="bank_balance").first()
        bank_balance = float(bank_balance_setting.value) if bank_balance_setting and bank_balance_setting.value else 0.0

        cash_received = db.session.query(func.sum(CashLedger.amount)).filter(CashLedger.transaction_type == "Received").scalar() or 0.0
        cash_used = db.session.query(func.sum(CashLedger.amount)).filter(CashLedger.transaction_type == "Used").scalar() or 0.0
        cash_in_hand = round(cash_received - cash_used, 2)
        
        not_given_expenses = Expense.query.filter_by(is_given=False).order_by(Expense.date.desc(), Expense.id.desc()).all()
        not_yet_given_total = round(sum(e.amount for e in not_given_expenses), 2)

        net_position = round(total_receivable + stock_value + bank_balance + cash_in_hand - total_payable - not_yet_given_total, 2)

        return render_template(
            "monthly_performance_report.html",
            monthly=monthly,
            totals=totals,
            total_receivable=total_receivable,
            total_payable=total_payable,
            stock_value=stock_value,
            bank_balance=bank_balance,
            cash_in_hand=cash_in_hand,
            not_yet_given_total=not_yet_given_total,
            not_given_expenses=not_given_expenses,
            net_position=net_position
        )

    @app.route("/reports/water-sales")
    def water_sales_report():
        selected_month = (request.args.get("month") or "").strip()

        base_q = (
            db.session.query(SaleItem, Sale, Product)
            .join(Sale, SaleItem.sale_id == Sale.id)
            .join(Product, SaleItem.product_id == Product.id)
            .filter(func.lower(Product.name).contains("water"))
        )

        months_rows = (
            db.session.query(func.strftime("%Y-%m", Sale.date).label("ym"))
            .join(SaleItem, SaleItem.sale_id == Sale.id)
            .join(Product, SaleItem.product_id == Product.id)
            .filter(func.lower(Product.name).contains("water"))
            .group_by("ym")
            .order_by(func.strftime("%Y-%m", Sale.date).desc())
            .all()
        )
        available_months = [r.ym for r in months_rows if r.ym]

        if selected_month:
            base_q = base_q.filter(func.strftime("%Y-%m", Sale.date) == selected_month)

        rows_raw = base_q.order_by(Sale.date.desc(), Sale.id.desc(), SaleItem.id.desc()).all()

        items = []
        total_qty = 0.0
        total_profit = 0.0
        for si, sale, prod in rows_raw:
            qty = float(si.quantity_kg or 0)
            rate = float(si.selling_rate_per_kg or 0)
            profit = qty * rate
            total_qty += qty
            total_profit += profit
            items.append({
                "sale_id": sale.id,
                "date": sale.date,
                "client_name": sale.client_name or "Unknown",
                "product_name": prod.name,
                "qty_kg": round(qty, 2),
                "rate": round(rate, 2),
                "profit": round(profit, 2),
            })

        return render_template(
            "water_sales_report.html",
            items=items,
            selected_month=selected_month,
            available_months=available_months,
            total_qty=round(total_qty, 2),
            total_profit=round(total_profit, 2),
        )

    @app.route("/settings/bank-balance", methods=["POST"])
    def update_bank_balance():
        balance_str = request.form.get("bank_balance", "0")
        try:
            balance = float(balance_str)
        except ValueError:
            balance = 0.0
            
        setting = AppSetting.query.filter_by(key="bank_balance").first()
        if not setting:
            setting = AppSetting(key="bank_balance", value=str(balance))
            db.session.add(setting)
        else:
            setting.value = str(balance)
            
        db.session.commit()
        flash("Bank balance updated successfully.", "success")
        return redirect(request.referrer or url_for('monthly_performance_report'))

    @app.route("/settings/cash-in-hand", methods=["POST"])
    def update_cash_in_hand():
        balance_str = request.form.get("cash_in_hand", "0")
        try:
            balance = float(balance_str)
        except ValueError:
            balance = 0.0
            
        setting = AppSetting.query.filter_by(key="cash_in_hand").first()
        if not setting:
            setting = AppSetting(key="cash_in_hand", value=str(balance))
            db.session.add(setting)
        else:
            setting.value = str(balance)
            
        db.session.commit()
        flash("Cash in hand updated successfully.", "success")
        return redirect(request.referrer or url_for('monthly_performance_report'))


    @app.route("/reports/monthly-pivot")
    def monthly_pivot_report():
        from collections import defaultdict

        # --- Determine selected month ---
        now = datetime.now()
        default_ym = now.strftime("%Y-%m")
        ym = (request.args.get("ym") or default_ym).strip()
        try:
            sel_year, sel_month = int(ym[:4]), int(ym[5:7])
        except (ValueError, IndexError):
            ym = default_ym
            sel_year, sel_month = now.year, now.month

        # --- All available months (for dropdown) ---
        months_raw = db.session.execute(
            text("SELECT DISTINCT strftime('%Y-%m', date) AS ym FROM sale ORDER BY ym DESC")
        ).mappings().all()
        available_months = [r["ym"] for r in months_raw]
        if ym not in available_months:
            available_months.insert(0, ym)

        # --- Fetch sale items for the selected month ---
        rows = db.session.execute(
            text("""
                SELECT
                    s.client_name,
                    COALESCE(p.name, 'Unknown') AS product_name,
                    ROUND(SUM(si.quantity_kg), 2) AS qty_kg
                FROM sale_item si
                JOIN sale s ON si.sale_id = s.id
                LEFT JOIN product p ON si.product_id = p.id
                WHERE strftime('%Y-%m', s.date) = :ym
                GROUP BY s.client_name, p.name
                ORDER BY s.client_name, p.name
            """),
            {"ym": ym}
        ).mappings().all()

        # --- Build pivot: {client: {product: qty_kg}} ---
        pivot = defaultdict(lambda: defaultdict(float))
        products_set = set()
        for r in rows:
            pivot[r["client_name"]][r["product_name"]] += float(r["qty_kg"] or 0)
            products_set.add(r["product_name"])

        clients = sorted(pivot.keys())
        products_list = sorted(products_set)

        # Row totals
        row_totals = {c: round(sum(pivot[c].values()), 2) for c in clients}
        # Column totals
        col_totals = {p: round(sum(pivot[c].get(p, 0) for c in clients), 2) for p in products_list}
        grand_total = round(sum(row_totals.values()), 2)

        # Convert defaultdict to plain dict for template
        pivot_plain = {c: dict(pivot[c]) for c in clients}

        # Pretty label for selected month
        try:
            sel_label = datetime(sel_year, sel_month, 1).strftime("%B %Y")
        except Exception:
            sel_label = ym

        return render_template(
            "monthly_pivot_report.html",
            ym=ym,
            sel_label=sel_label,
            available_months=available_months,
            clients=clients,
            products_list=products_list,
            pivot=pivot_plain,
            row_totals=row_totals,
            col_totals=col_totals,
            grand_total=grand_total,
        )


    # Reports & Export
    @app.route("/reports")
    def reports():
        client_rows_sql = text(
            """
            SELECT sale.client_name as client_name,
                   ROUND(SUM(sale_item.quantity_kg), 2) AS qty_kg,
                   ROUND(SUM(sale_item.selling_rate_per_kg * sale_item.quantity_kg), 2) AS sp
            FROM sale_item JOIN sale ON sale_item.sale_id = sale.id
            GROUP BY client_name
            ORDER BY sp DESC
            """
        )
        client_rows = db.session.execute(client_rows_sql).mappings().all()

        all_sales = Sale.query.all()
        client_pl = {}
        for s in all_sales:
            d = client_pl.setdefault(s.client_name, {"cp": 0.0, "pl": 0.0})
            d["cp"] += s.total_cp()
            d["pl"] += s.pl()

        enriched = []
        for row in client_rows:
            name = row["client_name"]
            cp_val = round(client_pl.get(name, {}).get("cp", 0.0), 2)
            pl_val = round(client_pl.get(name, {}).get("pl", 0.0), 2)
            enriched.append(
                {"client_name": name, "qty_kg": row["qty_kg"], "sp": row["sp"], "cp": cp_val, "pl": pl_val}
            )

        totals = {
            "qty_kg": round(sum(x["qty_kg"] for x in enriched), 2),
            "sp": round(sum(x["sp"] for x in enriched), 2),
            "cp": round(sum(x["cp"] for x in enriched), 2),
            "pl": round(sum(x["pl"] for x in enriched), 2),
        }

        return render_template("reports.html", rows=enriched, totals=totals)

    @app.route("/export.csv")
    def export_csv():
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            ["Date", "Client Name", "Quantity (kg)", "Rate/ kg (cost)", "Selling Rate/kg", "Freight", "SP Total", "CP (auto)", "P/L (auto)"]
        )
        for sale in Sale.query.order_by(Sale.date.asc(), Sale.id.asc()).all():
            for s in sale.items:
                writer.writerow(
                    [
                        sale.date.isoformat(),
                        sale.client_name,
                        round(s.quantity_kg, 2),
                        s.cost_rate_per_kg,
                        s.selling_rate_per_kg,
                        sale.freight,
                        round((s.selling_rate_per_kg or 0.0) * (s.quantity_kg or 0.0), 2),
                        round((s.cost_rate_per_kg or 0.0) * (s.quantity_kg or 0.0), 2),
                        round(
                            ((s.selling_rate_per_kg or 0.0) * (s.quantity_kg or 0.0))
                            - ((s.cost_rate_per_kg or 0.0) * (s.quantity_kg or 0.0)),
                            2,
                        ),
                    ]
                )

        mem = io.BytesIO()
        mem.write(output.getvalue().encode("utf-8"))
        mem.seek(0)
        fname = f"hcl_sales_export_{datetime.now(ZoneInfo('Asia/Kolkata')).strftime('%Y%m%d_%H%M%S')}.csv"
        return send_file(mem, as_attachment=True, download_name=fname, mimetype="text/csv")

    # Bottle types
    @app.route("/bottles")
    def bottles_list():
        q = (request.args.get("q") or "").strip()
        query = BottleType.query
        if q:
            query = query.filter(BottleType.label.ilike(f"%{q}%"))
        rows = query.order_by(BottleType.quantity_ltr.asc()).all()
        return render_template("bottle_list.html", rows=rows, q=q)

    @app.route("/bottles/new", methods=["GET", "POST"])
    @app.route("/bottles/<int:bt_id>/edit", methods=["GET", "POST"])
    def bottles_form(bt_id=None):
        bt = BottleType.query.get(bt_id) if bt_id else None
        if request.method == "POST":
            label = (request.form.get("label") or "").strip()
            quantity_ltr = _to_float(request.form.get("quantity_ltr"), 0.0)
            bottles_in_batch = _to_int(request.form.get("bottles_in_batch"), 1)
            can_price = _to_float(request.form.get("can_price"), 0.0)
            box_cost = _to_float(request.form.get("box_cost"), 0.0)
            selling_price_per_batch = _to_float(request.form.get("selling_price_per_batch"), 0.0)
            price_per_kg = _to_float(request.form.get("price_per_kg"), 0.0)

            if not label:
                flash("Label (e.g. '1 ltr') is required", "danger")
                return render_template("bottle_form.html", bt=bt)

            try:
                if not bt:
                    bt = BottleType(
                        label=label,
                        quantity_ltr=quantity_ltr,
                        bottles_in_batch=bottles_in_batch,
                        can_price=can_price,
                        box_cost=box_cost,
                        selling_price_per_batch=selling_price_per_batch,
                        price_per_kg=price_per_kg,
                    )
                    db.session.add(bt)
                else:
                    bt.label = label
                    bt.quantity_ltr = quantity_ltr
                    bt.bottles_in_batch = bottles_in_batch
                    bt.can_price = can_price
                    bt.box_cost = box_cost
                    bt.selling_price_per_batch = selling_price_per_batch
                    bt.price_per_kg = price_per_kg

                commit_or_rollback()
                flash("Bottle type saved", "success")
                return redirect(url_for("bottles_list"))
            except Exception as exc:
                flash(f"Error: {exc}", "danger")
        return render_template("bottle_form.html", bt=bt)

    @app.route("/bottles/<int:bt_id>/delete", methods=["POST"])
    def bottles_delete(bt_id):
        bt = BottleType.query.get_or_404(bt_id)
        try:
            db.session.delete(bt)
            commit_or_rollback()
            flash("Deleted bottle type", "info")
        except Exception as exc:
            flash(f"Error: {exc}", "danger")
        return redirect(url_for("bottles_list"))


    # --- Leads / Locations UI + API ---
    DEAL_CHOICES = ["Need To Visit", "In Discussion", "Deal Closed", "Deal Rejected"]

    @app.route("/leads")
    def leads_page():
        # renders page. JS will call the APIs below.
        return render_template("leads.html", deal_choices=DEAL_CHOICES)

        loc = Location.query.get_or_404(loc_id)
        try:
            db.session.delete(loc)
            commit_or_rollback()
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        return "", 204

    # Leads API
    @app.route("/api/leads", methods=["GET"])
    def api_leads_list():
        location_id = request.args.get("location_id", type=int)
        deal_status_param = request.args.get("deal_status")  # comma-separated string if multiple selected

        # Start query (newest created first)
        query = Lead.query.order_by(Lead.created_at.desc(), Lead.id.desc())

        # Optional: filter by location
        if location_id:
            query = query.filter(Lead.location_id == location_id)

        # Optional: filter by deal status (multi-select)
        if deal_status_param:
            # Example: "Need To Visit,Deal Closed"
            statuses = [s.strip() for s in deal_status_param.split(",") if s.strip()]
            if statuses:
                query = query.filter(Lead.deal_status.in_(statuses))

        rows = query.all()
        return jsonify([r.to_dict() for r in rows])

    @app.route("/api/leads", methods=["POST"])
    def api_leads_create():
        data = request.json or request.form
        name = (data.get("name") or "").strip()
        if not name:
            return jsonify({"error": "name required"}), 400
        location_id = data.get("location_id") or None
        if location_id == "":
            location_id = None
        if location_id:
            try:
                location_id = int(location_id)
            except Exception:
                location_id = None
        indiamart_link = (data.get("indiamart_link") or "").strip() or None
        deal_status = (data.get("deal_status") or "").strip() or None
        comments = (data.get("comments") or "").strip() or None
        address = (data.get("address") or "").strip() or None
        google_maps_link = (data.get("google_maps_link") or "").strip() or None

        lead = Lead(
            name=name,
            location_id=location_id,
            indiamart_link=indiamart_link,
            deal_status=deal_status,
            comments=comments,
            address=address,
            google_maps_link=google_maps_link
        )
        db.session.add(lead)
        try:
            commit_or_rollback()
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        return jsonify(lead.to_dict()), 201

    @app.route("/api/leads/<int:lead_id>", methods=["PUT", "PATCH"])
    def api_leads_update(lead_id):
        lead = Lead.query.get_or_404(lead_id)
        data = request.json or request.form
        # update only provided fields
        if "name" in data:
            lead.name = (data.get("name") or "").strip()
        if "location_id" in data:
            locid = data.get("location_id")
            if locid == "":
                lead.location_id = None
            else:
                try:
                    lead.location_id = int(locid) if locid is not None else None
                except Exception:
                    lead.location_id = None
        if "indiamart_link" in data:
            lead.indiamart_link = (data.get("indiamart_link") or "").strip() or None
        if "deal_status" in data:
            lead.deal_status = (data.get("deal_status") or "").strip() or None
        if "comments" in data:
            lead.comments = (data.get("comments") or "").strip() or None
        if "address" in data:
            lead.address = (data.get("address") or "").strip() or None
        if "google_maps_link" in data:
            lead.google_maps_link = (data.get("google_maps_link") or "").strip() or None

        try:
            commit_or_rollback()
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        return jsonify(lead.to_dict()), 200

    @app.route("/api/leads/<int:lead_id>", methods=["DELETE"])
    def api_leads_delete(lead_id):
        lead = Lead.query.get_or_404(lead_id)
        try:
            db.session.delete(lead)
            commit_or_rollback()
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        return "", 204

    # -------------------------
    # Locations standalone page
    # -------------------------
    @app.route("/locations")
    def locations_page():
        # renders a dedicated locations management page
        return render_template("locations.html")

    # API: list/create/update/delete locations (reusable by leads page)
    @app.route("/api/locations", methods=["GET"])
    def api_locations_list():
        rows = Location.query.order_by(Location.name.asc()).all()
        out = [{"id": r.id, "name": r.name} for r in rows]
        return jsonify(out)

    @app.route("/api/locations", methods=["POST"])
    def api_locations_create():
        data = request.json or request.form
        print(data)
        name = (data.get("name") or "").strip()
        if not name:
            return jsonify({"error": "name required"}), 400
        existing = Location.query.filter_by(name=name).first()
        if existing:
            return jsonify({"error": "already exists"}), 400
        loc = Location(name=name)
        db.session.add(loc)
        try:
            commit_or_rollback()
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        return jsonify({"id": loc.id, "name": loc.name}), 201

    @app.route("/api/locations/<int:loc_id>", methods=["DELETE"])
    def api_locations_delete(loc_id):
        loc = Location.query.get_or_404(loc_id)
        try:
            db.session.delete(loc)
            commit_or_rollback()
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        return "", 204

    @app.route("/api/locations/<int:loc_id>", methods=["PUT", "PATCH"])
    def api_locations_update(loc_id):
        loc = Location.query.get_or_404(loc_id)
        data = request.json or request.form
        name = (data.get("name") or "").strip()
        if not name:
            return jsonify({"error": "name required"}), 400
        # check uniqueness
        other = Location.query.filter(Location.name == name, Location.id != loc.id).first()
        if other:
            return jsonify({"error": "another location with same name exists"}), 400
        loc.name = name
        try:
            commit_or_rollback()
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500
        return jsonify({"id": loc.id, "name": loc.name})


    @app.route("/api/sms/ingest", methods=["POST"])
    def api_sms_ingest():
        import re
        data = request.json or {}
        raw_sms = data.get("raw_sms", "").strip()
        sender = data.get("sender", "").strip()

        if not raw_sms:
            return jsonify({"error": "Missing raw_sms"}), 400

        # Dedupe (auto-clean orphaned log if the BankTransaction was already deleted)
        existing = SmsIngestLog.query.filter_by(raw_sms=raw_sms).first()
        if existing:
            if existing.target_table == "bank_transaction" and existing.target_id:
                if not BankTransaction.query.get(existing.target_id):
                    db.session.delete(existing)
                    db.session.flush()
                    existing = None
            if existing:
                return jsonify({"status": "duplicate", "target_table": existing.target_table, "target_id": existing.target_id}), 200

        lower_sms = raw_sms.lower()
        if "payment of rs" in lower_sms and "received" in lower_sms and "credit card" in lower_sms:
            log = SmsIngestLog(raw_sms=raw_sms, sender=sender, target_table="ignored")
            db.session.add(log)
            db.session.commit()
            return jsonify({"status": "ignored_payment"}), 200

        amount_match = re.search(r'(?:rs\.?|inr)\s*([\d,]+\.?\d*)', lower_sms)
        amount = 0.0
        if amount_match:
            try:
                amount = float(amount_match.group(1).replace(",", ""))
            except Exception:
                pass

        is_credit_card = False
        if "credit card" in lower_sms or "card ending" in lower_sms or "spent using" in lower_sms:
            is_credit_card = True
        elif sender.upper() in ["HDFCBK", "ICICIT", "SBICRD", "AXISBK", "AMEX"]:
            if "card" in lower_sms:
                is_credit_card = True

        txn_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        billing_month = compute_cc_billing_month(txn_date, get_cc_cycle_start_day())

        if is_credit_card:
            bank = sender.upper() if sender else "Unknown"
            last4_match = re.search(r'ending (?:\s*with\s*)?(?:\w+)?\s*(\d{4})', lower_sms)
            if not last4_match:
                last4_match = re.search(r'[xX]+(\d{4})', lower_sms)
            last4 = last4_match.group(1) if last4_match else "0000"

            cce = CreditCardExpense(
                card_bank=bank,
                card_last4=last4,
                amount=amount,
                merchant="Extracted from SMS",
                txn_date=txn_date,
                category="Uncategorized",
                billing_month=billing_month,
                status="unbilled",
                raw_sms=raw_sms,
                source="sms"
            )
            db.session.add(cce)
            db.session.commit()

            log = SmsIngestLog(raw_sms=raw_sms, sender=sender, target_table="credit_card", target_id=cce.id)
            db.session.add(log)
            db.session.commit()
            return jsonify({"status": "created", "target_table": "credit_card", "id": cce.id}), 201
        else:
            e = Expense(
                date=txn_date,
                category="Uncategorized",
                description=f"SMS: {raw_sms[:50]}...",
                amount=amount,
                mode="Bank",
                is_given=False
            )
            db.session.add(e)
            db.session.commit()

            log = SmsIngestLog(raw_sms=raw_sms, sender=sender, target_table="expense", target_id=e.id)
            db.session.add(log)
            db.session.commit()
            return jsonify({"status": "created", "target_table": "expense", "id": e.id}), 201

    @app.route("/api/bank-sms/ingest", methods=["POST"])
    def api_bank_sms_ingest():
        """Dedicated Bank Credit/Debit SMS ingest endpoint (for Android MacroDroid)."""
        import re

        expected_token = (os.environ.get("BANK_SMS_TOKEN") or "").strip()
        if expected_token:
            supplied = (request.headers.get("X-API-Key") or request.args.get("token") or "").strip()
            if supplied != expected_token:
                return jsonify({"error": "Unauthorized"}), 401

        data = request.get_json(silent=True) or request.form or {}
        raw_sms = (data.get("raw_sms") or "").strip()
        sender = (data.get("sender") or "").strip()
        if not raw_sms:
            return jsonify({"error": "Missing raw_sms"}), 400

        # Dedupe (auto-clean orphaned log if the BankTransaction was already deleted)
        existing = SmsIngestLog.query.filter_by(raw_sms=raw_sms).first()
        if existing:
            if existing.target_table == "bank_transaction" and existing.target_id:
                if not BankTransaction.query.get(existing.target_id):
                    db.session.delete(existing)
                    db.session.flush()
                    existing = None
            if existing:
                return jsonify({"status": "duplicate", "target_table": existing.target_table, "target_id": existing.target_id}), 200

        lower_sms = raw_sms.lower()
        amount_match = re.search(r'(?:rs\.?:?|inr)\s*([\d,]+\.?\d*)', lower_sms)
        amount = 0.0
        if amount_match:
            try:
                amount = float(amount_match.group(1).replace(",", ""))
            except Exception:
                pass

        txn_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        date_match = re.search(r'(\d{2})[-/](\d{2})[-/](\d{4})', raw_sms)
        if date_match:
            try:
                txn_date = date(int(date_match.group(3)), int(date_match.group(2)), int(date_match.group(1)))
            except Exception:
                pass

        is_credit = any(k in lower_sms for k in ("credited", "received", "deposited"))
        is_debit = any(k in lower_sms for k in ("debited", "withdrawn", "paid", "sent"))
        txn_type = "Credit" if (is_credit and not is_debit) else "Debit"

        acct_match = re.search(r'(?:a/c|acct|account)\s*(?:no\.?\s*)?[\*xX]*(\d{3,4})', raw_sms, re.IGNORECASE)
        account_last4 = acct_match.group(1) if acct_match else ""

        bal_match = re.search(r'avl\.?\s*bal(?:ance)?\s*(?:is\s*)?(?:rs\.?:?|inr)\s*([\d,]+\.?\d*)', lower_sms)
        avl_balance = None
        if bal_match:
            try:
                avl_balance = round(float(bal_match.group(1).replace(",", "")), 2)
            except Exception:
                avl_balance = None

        utr_match = re.search(r'(?:utr|ref(?:erence)?(?:\s*no\.?)?)[\s:]+([A-Za-z0-9/_-]+)', raw_sms, re.IGNORECASE)
        reference_no = utr_match.group(1).strip(".,") if utr_match else ""

        party_info = ""
        by_match = re.search(r'\bby\s+(.+?)(?=\s+(?:utr|avl\.?\s*bal|not\s+you|$))', raw_sms, re.IGNORECASE)
        if by_match:
            party_info = by_match.group(1).strip(" .,-")
        else:
            fvg_match = re.search(r'fvg[:\s]+(.+?)(?=\s+(?:avl\.?\s*bal|not\s+you|$))', raw_sms, re.IGNORECASE)
            if fvg_match:
                party_info = fvg_match.group(1).strip(" .,-")

        bank_name = sender.upper() if sender else ""
        if "union bank" in lower_sms:
            bank_name = "Union Bank of India"
        elif "hdfc" in lower_sms:
            bank_name = "HDFC Bank"
        elif "icici" in lower_sms:
            bank_name = "ICICI Bank"
        elif "sbi" in lower_sms or "state bank" in lower_sms:
            bank_name = "SBI"
        elif "axis" in lower_sms:
            bank_name = "Axis Bank"

        bt = BankTransaction(
            txn_date=txn_date,
            txn_type=txn_type,
            amount=round(amount, 2),
            account_last4=account_last4 or None,
            bank_name=bank_name or None,
            party_info=party_info[:255] if party_info else None,
            reference_no=reference_no[:120] if reference_no else None,
            avl_balance=avl_balance,
            raw_sms=raw_sms,
            source="sms",
        )
        db.session.add(bt)
        db.session.flush()

        if avl_balance is not None:
            _set_app_setting("bank_balance", str(avl_balance))
        else:
            cur_bal = _to_float(_get_app_setting("bank_balance", "0"), 0.0)
            new_bal = round(cur_bal + amount if txn_type == "Credit" else cur_bal - amount, 2)
            _set_app_setting("bank_balance", str(new_bal))

        log = SmsIngestLog(raw_sms=raw_sms, sender=sender, target_table="bank_transaction", target_id=bt.id)
        db.session.add(log)
        db.session.commit()
        return jsonify({
            "status": "created",
            "target_table": "bank_transaction",
            "id": bt.id,
            "txn_type": txn_type,
            "amount": bt.amount,
            "avl_balance": avl_balance,
        }), 201


    @app.route("/credit-card-expenses")
    def cc_expenses_list():
        card_filter = (request.args.get("card") or "").strip()
        month_filter = (request.args.get("month") or "").strip()

        cc_start_day = get_cc_cycle_start_day()
        today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        current_billing_month = compute_cc_billing_month(today_ist, cc_start_day)
        current_cycle_start, current_cycle_end = get_cc_cycle_range(current_billing_month, cc_start_day)

        selected_cycle_range = None
        default_expense_date = current_cycle_end.isoformat()
        if month_filter:
            try:
                c_start, c_end = get_cc_cycle_range(month_filter, cc_start_day)
                selected_cycle_range = (c_start, c_end)
                default_expense_date = c_end.isoformat()
            except Exception:
                selected_cycle_range = None

        query = CreditCardExpense.query
        
        if card_filter:
            query = query.filter(CreditCardExpense.card_bank.ilike(f"%{card_filter}%"))
            
        if month_filter:
            query = query.filter(CreditCardExpense.billing_month == month_filter)

        expenses = query.order_by(CreditCardExpense.txn_date.desc(), CreditCardExpense.id.desc()).all()
        total = round(sum((e.amount or 0.0) for e in expenses), 2)
        categories = ExpenseCategory.query.order_by(ExpenseCategory.name).all()

        # Count how many CC rows share each linked expense_id (for consolidated badge)
        from collections import Counter
        linked_ids = [e.expense_id for e in expenses if e.expense_id]
        shared_expense_counts = Counter(linked_ids)

        cc_page, pagination = paginate_items(expenses)
        return render_template(
            "credit_card_expenses.html",
            expenses=cc_page,
            pagination=pagination,
            total=total,
            card_filter=card_filter,
            month_filter=month_filter,
            categories=categories,
            cc_start_day=cc_start_day,
            current_billing_month=current_billing_month,
            current_cycle_start=current_cycle_start,
            current_cycle_end=current_cycle_end,
            selected_cycle_range=selected_cycle_range,
            default_expense_date=default_expense_date,
            shared_expense_counts=shared_expense_counts
        )

    @app.route("/credit-card-expenses/settings", methods=["POST"])
    def cc_expenses_settings():
        try:
            start_day = int(request.form.get("cc_billing_start_day") or 17)
            if start_day < 1 or start_day > 28:
                raise ValueError("Billing cycle start day must be between 1 and 28.")

            setting = AppSetting.query.filter_by(key="cc_billing_start_day").first()
            if not setting:
                setting = AppSetting(key="cc_billing_start_day", value=str(start_day))
                db.session.add(setting)
            else:
                setting.value = str(start_day)

            recalc = request.form.get("recalculate_from_enabled") == "on"
            recalc_from_str = (request.form.get("recalculate_from_date") or "").strip()
            updated_count = 0

            if recalc and recalc_from_str:
                from_date = _parse_date(recalc_from_str)
                rows = CreditCardExpense.query.filter(CreditCardExpense.txn_date >= from_date).all()
                for row in rows:
                    new_bm = compute_cc_billing_month(row.txn_date, start_day)
                    if row.billing_month != new_bm:
                        row.billing_month = new_bm
                        updated_count += 1

            db.session.commit()
            if recalc and recalc_from_str:
                flash(f"Billing cycle saved (Day {start_day}). Updated billing month for {updated_count} CC entry(s) from {recalc_from_str} onward.", "success")
            else:
                flash(f"Billing cycle saved (Day {start_day}). Applies to new entries going forward.", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Error saving billing cycle settings: {exc}", "danger")

        return redirect(request.referrer or url_for('cc_expenses_list'))

    @app.route("/credit-card-expenses/new", methods=["GET", "POST"])
    @app.route("/credit-card-expenses/<int:expense_id>/edit", methods=["GET", "POST"])
    def cc_expenses_form(expense_id=None):
        expense = None
        if expense_id:
            expense = CreditCardExpense.query.get_or_404(expense_id)

        cc_start_day = get_cc_cycle_start_day()
        today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        default_billing_month = compute_cc_billing_month(today_ist, cc_start_day)

        if request.method == "POST":
            card_bank = request.form.get("card_bank")
            card_last4 = request.form.get("card_last4")
            amount = float(request.form.get("amount") or 0)
            merchant = request.form.get("merchant")
            txn_date = request.form.get("txn_date")
            category = request.form.get("category", "Uncategorized")
            billing_month = (request.form.get("billing_month") or "").strip()
            status = request.form.get("status", "unbilled")
            raw_sms = request.form.get("raw_sms")

            try:
                date_obj = datetime.strptime(txn_date, "%Y-%m-%d").date()
            except Exception:
                date_obj = today_ist

            if not billing_month:
                billing_month = compute_cc_billing_month(date_obj, cc_start_day)

            if not expense:
                expense = CreditCardExpense(source="manual")
                db.session.add(expense)

            expense.card_bank = card_bank
            expense.card_last4 = card_last4
            expense.amount = amount
            expense.merchant = merchant
            expense.txn_date = date_obj
            expense.category = category
            expense.billing_month = billing_month
            expense.status = status
            expense.raw_sms = raw_sms

            db.session.commit()
            flash("Credit card expense saved successfully", "success")
            return redirect(url_for('cc_expenses_list'))

        categories = ExpenseCategory.query.order_by(ExpenseCategory.name).all()
        return render_template(
            "cc_expense_form.html",
            expense=expense,
            categories=categories,
            cc_start_day=cc_start_day,
            default_date=today_ist.isoformat(),
            default_billing_month=default_billing_month
        )

    @app.route("/credit-card-expenses/<int:expense_id>/delete", methods=["POST"])
    def cc_expenses_delete(expense_id):
        expense = CreditCardExpense.query.get_or_404(expense_id)
        db.session.delete(expense)
        db.session.commit()
        flash("Credit card expense deleted", "info")
        return redirect(url_for('cc_expenses_list'))

    @app.route("/credit-card-expenses/update-status", methods=["POST"])
    def cc_expenses_update_status():
        month = request.form.get("month")
        card = request.form.get("card")
        new_status = request.form.get("status")
        
        if month and new_status:
            query = CreditCardExpense.query.filter_by(billing_month=month)
            if card:
                query = query.filter(CreditCardExpense.card_bank.ilike(f"%{card}%"))
            
            updated = query.update({"status": new_status})
            db.session.commit()
            flash(f"Updated status to {new_status} for {updated} rows", "success")
            
        return redirect(url_for('cc_expenses_list', month=month, card=card))

    @app.route("/credit-card-expenses/bulk-copy", methods=["POST"])
    def cc_expenses_bulk_copy():
        raw_ids = request.form.getlist("cc_expense_ids")
        category = (request.form.get("target_category") or "").strip()
        expense_date_str = (request.form.get("expense_date") or "").strip()
        combine_single = request.form.get("combine_single") == "on"
        return_month = (request.form.get("return_month") or "").strip()
        return_card = (request.form.get("return_card") or "").strip()

        # Deduplicate IDs (in case desktop & mobile DOM both hold inputs)
        expense_ids = []
        seen = set()
        for raw in raw_ids:
            try:
                val = int(raw)
                if val not in seen:
                    seen.add(val)
                    expense_ids.append(val)
            except Exception:
                continue

        if not expense_ids or not category:
            flash("Please select at least one transaction and a category.", "warning")
            return redirect(url_for('cc_expenses_list', month=return_month or None, card=return_card or None))

        target_date = None
        if expense_date_str:
            try:
                target_date = _parse_date(expense_date_str)
            except Exception:
                target_date = None

        valid_rows = []
        for eid in expense_ids:
            cc_exp = CreditCardExpense.query.get(eid)
            if cc_exp and not cc_exp.expense_id:
                valid_rows.append(cc_exp)

        if not valid_rows:
            flash("No uncopied transactions selected.", "warning")
            return redirect(url_for('cc_expenses_list', month=return_month or None, card=return_card or None))

        if combine_single:
            billing_months = sorted(set(r.billing_month for r in valid_rows if r.billing_month))
            bm_label = ", ".join(billing_months) if billing_months else ""

            if not target_date:
                dates = sorted(r.txn_date for r in valid_rows if r.txn_date)
                if len(billing_months) == 1:
                    try:
                        _, c_end = get_cc_cycle_range(billing_months[0], get_cc_cycle_start_day())
                        target_date = c_end
                    except Exception:
                        target_date = dates[-1] if dates else datetime.now(ZoneInfo("Asia/Kolkata")).date()
                else:
                    target_date = dates[-1] if dates else datetime.now(ZoneInfo("Asia/Kolkata")).date()

            # Check for an existing unpaid CC Expense for the same billing month & category to top-up/merge
            existing_exp = None
            if len(billing_months) == 1:
                bm = billing_months[0]
                existing_cc = (
                    CreditCardExpense.query
                    .join(Expense, CreditCardExpense.expense_id == Expense.id)
                    .filter(
                        CreditCardExpense.billing_month == bm,
                        Expense.category == category,
                        Expense.mode == "CC",
                        Expense.is_given == False
                    )
                    .order_by(Expense.id.desc())
                    .first()
                )
                if existing_cc:
                    existing_exp = Expense.query.get(existing_cc.expense_id)

            if existing_exp:
                for r in valid_rows:
                    r.expense_id = existing_exp.id
                db.session.flush()

                all_linked = CreditCardExpense.query.filter_by(expense_id=existing_exp.id).all()
                new_total = round(sum((r.amount or 0.0) for r in all_linked), 2)
                all_dates = sorted(r.txn_date for r in all_linked if r.txn_date)
                date_span = f"{all_dates[0].strftime('%d %b')} - {all_dates[-1].strftime('%d %b')}" if all_dates else ""
                span_part = f" [{date_span}]" if date_span else ""

                existing_exp.amount = new_total
                existing_exp.date = target_date
                existing_exp.description = f"CC Bill ({bm_label}): {len(all_linked)} txns{span_part}"

                db.session.commit()
                flash(f"Added {len(valid_rows)} CC txn(s) to existing {bm_label} '{category}' bill (New Total: ₹{new_total:,.2f} across {len(all_linked)} txns).", "success")
            else:
                total_amt = round(sum((r.amount or 0.0) for r in valid_rows), 2)
                dates = sorted(r.txn_date for r in valid_rows if r.txn_date)

                if len(valid_rows) == 1:
                    r = valid_rows[0]
                    desc = f"CC: {r.merchant or 'Expense'} ({r.card_bank} x{r.card_last4}) [Swipe: {r.txn_date.strftime('%d %b')}]"
                else:
                    date_span = f"{dates[0].strftime('%d %b')} - {dates[-1].strftime('%d %b')}" if dates else ""
                    bm_part = f" ({bm_label})" if bm_label else ""
                    span_part = f" [{date_span}]" if date_span else ""
                    desc = f"CC Bill{bm_part}: {len(valid_rows)} txns{span_part}"

                e = Expense(
                    date=target_date,
                    category=category,
                    description=desc,
                    amount=total_amt,
                    mode="CC",
                    is_given=False
                )
                db.session.add(e)
                db.session.flush()
                for r in valid_rows:
                    r.expense_id = e.id

                db.session.commit()
                flash(f"Combined {len(valid_rows)} CC transaction(s) into 1 Expense (₹{total_amt:,.2f} on {target_date.strftime('%d %b %Y')}) under '{category}'.", "success")
        else:
            count = 0
            for r in valid_rows:
                row_date = target_date or r.txn_date
                swipe_note = f" [Swipe: {r.txn_date.strftime('%d %b')}]" if row_date != r.txn_date else ""
                e = Expense(
                    date=row_date,
                    category=category,
                    description=f"CC: {r.merchant} ({r.card_bank} x{r.card_last4}){swipe_note}",
                    amount=r.amount,
                    mode="CC",
                    is_given=False
                )
                db.session.add(e)
                db.session.flush()
                r.expense_id = e.id
                count += 1

            db.session.commit()
            flash(f"Copied {count} CC transaction(s) as individual Expenses under '{category}'.", "success")

        return redirect(url_for('cc_expenses_list', month=return_month or None, card=return_card or None))

    @app.route("/credit-card-expenses/<int:expense_id>/uncopy", methods=["POST"])
    def cc_expenses_uncopy(expense_id):
        cc_exp = CreditCardExpense.query.get_or_404(expense_id)
        if cc_exp.expense_id:
            target_eid = cc_exp.expense_id
            cc_exp.expense_id = None
            db.session.flush()

            remaining = CreditCardExpense.query.filter_by(expense_id=target_eid).all()
            e = Expense.query.get(target_eid)
            if not remaining:
                if e:
                    db.session.delete(e)
                db.session.commit()
                flash("Unlinked transaction and removed Expense.", "success")
            else:
                if e:
                    new_total = round(sum((r.amount or 0.0) for r in remaining), 2)
                    e.amount = new_total
                    if len(remaining) == 1:
                        r = remaining[0]
                        e.description = f"CC: {r.merchant or 'Expense'} ({r.card_bank} x{r.card_last4}) [Swipe: {r.txn_date.strftime('%d %b')}]"
                    else:
                        bms = sorted(set(r.billing_month for r in remaining if r.billing_month))
                        bm_part = f" ({', '.join(bms)})" if bms else ""
                        all_dates = sorted(r.txn_date for r in remaining if r.txn_date)
                        span_part = f" [{all_dates[0].strftime('%d %b')} - {all_dates[-1].strftime('%d %b')}]" if all_dates else ""
                        e.description = f"CC Bill{bm_part}: {len(remaining)} txns{span_part}"
                db.session.commit()
                flash(f"Removed 1 transaction from combined Expense (Updated Total: ₹{e.amount:,.2f}, {len(remaining)} txns left).", "success")
        return redirect(request.referrer or url_for('cc_expenses_list'))

    @app.route("/expenses")
    def expenses_list():

        q = (request.args.get("q") or "").strip()
        category_filter = request.args.get("category")
        month_filter = (request.args.get("month") or "").strip()
        start_date = (request.args.get("start_date") or "").strip()
        end_date = (request.args.get("end_date") or "").strip()
        given_filter = request.args.get("given")

        query = Expense.query

        if q:
            query = query.filter(
                db.or_(
                    Expense.category.ilike(f"%{q}%"),
                    Expense.description.ilike(f"%{q}%")
                )
            )
        
        if category_filter:
            query = query.filter(Expense.category == category_filter)
        
        if month_filter:
            query = query.filter(db.func.strftime('%Y-%m', Expense.date) == month_filter)

        if start_date:
            try:
                query = query.filter(Expense.date >= _parse_date(start_date))
            except Exception:
                pass

        if end_date:
            try:
                query = query.filter(Expense.date <= _parse_date(end_date))
            except Exception:
                pass

        if given_filter == "0":
            query = query.filter(Expense.is_given == False)
        elif given_filter == "1":
            query = query.filter(Expense.is_given == True)

        expenses = query.order_by(
            Expense.date.desc(),
            Expense.id.desc()
        ).all()

        total = sum(e.amount for e in expenses)
        employees = Employee.query.order_by(Employee.name).all()
        categories = [c.name for c in ExpenseCategory.query.order_by(ExpenseCategory.name).all()]
        existing_exp_cats = [row[0] for row in db.session.query(Expense.category).distinct().all() if row[0]]
        filter_categories = sorted(set(categories) | set(existing_exp_cats), key=lambda x: x.lower())
        active_loans = Loan.query.filter_by(is_closed=False).all()
        today = date.today().isoformat()

        expenses_page, pagination = paginate_items(expenses)
        return render_template(
            "expenses_list.html",
            expenses=expenses_page,
            pagination=pagination,
            total=round(total,2),
            q=q,
            category_filter=category_filter,
            month_filter=month_filter,
            start_date=start_date,
            end_date=end_date,
            given_filter=given_filter,
            employees=employees,
            categories=categories,
            filter_categories=filter_categories,
            active_loans=active_loans,
            today=today
        )




    @app.route("/expenses/new", methods=["GET","POST"])
    @app.route("/expenses/<int:expense_id>/edit", methods=["GET","POST"])
    def expenses_form(expense_id=None):

        expense = Expense.query.get(expense_id) if expense_id else None
        employees = Employee.query.order_by(Employee.name).all()
        categories = [c.name for c in ExpenseCategory.query.order_by(ExpenseCategory.name).all()]
        active_loans = Loan.query.filter_by(is_closed=False).all()

        if request.method == "GET" and not expense_id:
            return redirect(url_for("expenses_list", add=1))

        if request.method == "POST":
            try:
                date = _parse_date(request.form.get("date"))
                category = request.form.get("category")
                description = request.form.get("description")
                amount = float(request.form.get("amount"))
                mode = request.form.get("mode")
                employee_id_raw = request.form.get("employee_id")
                employee_id = int(employee_id_raw) if employee_id_raw else None
                loan_id_raw = request.form.get("loan_id")
                loan_id = int(loan_id_raw) if loan_id_raw else None
                is_given = (request.form.get("is_given") == "on")
                
                is_new = not expense

                if is_new:
                    expense = Expense(
                        date=date,
                        category=category,
                        description=description,
                        amount=amount,
                        mode=mode,
                        employee_id=employee_id,
                        loan_id=loan_id,
                        is_given=is_given
                    )
                    db.session.add(expense)
                else:
                    expense.date = date
                    expense.category = category
                    expense.description = description
                    expense.amount = amount
                    expense.mode = mode
                    expense.employee_id = employee_id
                    expense.loan_id = loan_id
                    expense.is_given = is_given
                
                db.session.flush()

                if is_new and category == "Loan" and loan_id:
                    rep = LoanRepayment(loan_id=loan_id, date=date, amount=amount, mode=mode, notes=description)
                    db.session.add(rep)
                    db.session.flush()
                    loan_obj = Loan.query.get(loan_id)
                    if loan_obj and loan_obj.total_repaid() >= loan_obj.total_due():
                        loan_obj.is_closed = True

                commit_or_rollback()

                flash("Expense saved", "success")
                return redirect(url_for("expenses_list"))

            except Exception as exc:
                flash(str(exc), "danger")

        return render_template(
            "expense_form.html",
            expense=expense,
            categories=categories,
            employees=employees,
            active_loans=active_loans
        )



    @app.route("/expenses/<int:expense_id>/delete", methods=["POST"])
    def expenses_delete(expense_id):

        expense = Expense.query.get_or_404(expense_id)

        # Unlink any CreditCardExpense rows pointing to this Expense
        CreditCardExpense.query.filter_by(expense_id=expense.id).update({"expense_id": None})

        db.session.delete(expense)
        commit_or_rollback()

        flash("Expense deleted", "info")

        return redirect(url_for("expenses_list"))

    @app.route("/expenses/<int:expense_id>/toggle-given", methods=["POST"])
    def expense_toggle_given(expense_id):
        expense = Expense.query.get_or_404(expense_id)
        expense.is_given = not expense.is_given
        commit_or_rollback()
        status_text = "marked as Given" if expense.is_given else "marked as Not Yet Given"
        flash(f"Expense '{expense.description or expense.category}' (₹{expense.amount:,.2f}) {status_text}.", "success")
        return redirect(request.referrer or url_for('monthly_performance_report'))

    @app.route("/expenses/<int:expense_id>/partial-pay", methods=["POST"])
    def expense_partial_pay(expense_id):
        expense = Expense.query.get_or_404(expense_id)
        if expense.is_given:
            flash("This expense is already marked as Given.", "warning")
            return redirect(request.referrer or url_for("expenses_list"))

        try:
            paid_amount = round(float(request.form.get("paid_amount", "0")), 2)
        except ValueError:
            paid_amount = 0.0

        if paid_amount <= 0 or paid_amount > round(expense.amount, 2) + 0.001:
            flash(f"Enter a valid amount between ₹0.01 and ₹{expense.amount:,.2f}.", "danger")
            return redirect(request.referrer or url_for("expenses_list"))

        paid_date_str = (request.form.get("paid_date") or "").strip()
        try:
            paid_date = datetime.strptime(paid_date_str, "%Y-%m-%d").date() if paid_date_str else (expense.date or date.today())
        except ValueError:
            paid_date = expense.date or date.today()

        paid_mode = (request.form.get("paid_mode") or expense.mode or "Cash").strip()
        note = (request.form.get("note") or "").strip()

        remaining = round(expense.amount - paid_amount, 2)
        if remaining <= 0.01:
            expense.is_given = True
            expense.mode = paid_mode
            commit_or_rollback()
            flash(f"Full amount ₹{expense.amount:,.2f} marked as Given.", "success")
            return redirect(request.referrer or url_for("expenses_list"))

        expense.amount = remaining
        base_desc = expense.description or expense.category
        partial_desc = f"{base_desc} (Partial)" + (f" - {note}" if note else "")

        paid_entry = Expense(
            date=paid_date,
            category=expense.category,
            employee_id=expense.employee_id,
            loan_id=expense.loan_id,
            description=partial_desc[:300],
            amount=paid_amount,
            mode=paid_mode,
            is_given=True,
        )
        db.session.add(paid_entry)
        commit_or_rollback()

        flash(
            f"Partial payment of ₹{paid_amount:,.2f} marked as Given. Remaining Not Given: ₹{remaining:,.2f}.",
            "success",
        )
        return redirect(request.referrer or url_for("expenses_list"))


# -----------------------------------------------------------------------------
# CLI helpers
# -----------------------------------------------------------------------------
def register_cli(app: Flask) -> None:
    @app.cli.command("init-db")
    def init_db():
        db.create_all()
        print("Database initialized OK")

    @app.cli.command("seed-bottles")
    def seed_bottles():
        data = [
            {"label": "1 ltr", "quantity_ltr": 1.0, "bottles_in_batch": 12, "can_price": 4.25, "price_per_kg": 9.0, "box_cost": 21, "selling_price_per_batch": 170},
            {"label": "0.5 ltr", "quantity_ltr": 0.5, "bottles_in_batch": 24, "can_price": 6.0, "price_per_kg": 9.0, "box_cost": 21, "selling_price_per_batch": 220},
            {"label": "5 ltr", "quantity_ltr": 5.0, "bottles_in_batch": 1, "can_price": 15.0, "price_per_kg": 9.0, "box_cost": 0.0, "selling_price_per_batch": 80},
        ]
        created = 0
        for d in data:
            existing = BottleType.query.filter_by(label=d["label"]).first()
            if existing:
                existing.quantity_ltr = d["quantity_ltr"]
                existing.bottles_in_batch = d["bottles_in_batch"]
                existing.can_price = d["can_price"]
                existing.price_per_kg = d["price_per_kg"]
                existing.box_cost = d["box_cost"]
                existing.selling_price_per_batch = d["selling_price_per_batch"]
            else:
                bt = BottleType(**d)
                db.session.add(bt)
                created += 1
        commit_or_rollback()
        print(f"Seeded bottle master. Created: {created}")
    

    # ── Loans ──────────────────────────────────────────────────────────────────
    @app.route("/loans", methods=["GET", "POST"])
    def loans_list():
        if request.method == "POST":
            party    = (request.form.get("party_name") or "").strip()
            lname    = (request.form.get("loan_name") or "").strip()
            ltype    = request.form.get("loan_type") or "given"
            principal = _to_float(request.form.get("principal"), 0.0)
            rate     = _to_float(request.form.get("interest_rate"), 0.0)
            date_str = request.form.get("date_issued") or ""
            due_str  = request.form.get("due_date") or ""
            notes    = (request.form.get("notes") or "").strip()
            is_emi   = request.form.get("is_emi_based") == "on"
            freq     = "monthly" if is_emi else "one_time"

            if not party or principal <= 0:
                flash("Party name and principal amount are required.", "warning")
                return redirect(url_for("loans_list"))

            try:
                issued = _parse_date(date_str)
            except Exception:
                flash("Invalid issue date.", "danger")
                return redirect(url_for("loans_list"))

            due = None
            if due_str:
                try:
                    due = _parse_date(due_str)
                except Exception:
                    pass

            tot_emi = 0
            if freq == 'monthly' and due and issued:
                tot_emi = (due.year - issued.year) * 12 + due.month - issued.month
                if tot_emi < 0:
                    tot_emi = 0

            loan = Loan(
                loan_name=lname,
                loan_type=ltype,
                party_name=party,
                principal=principal,
                interest_rate=rate,
                date_issued=issued,
                due_date=due,
                notes=notes or None,
                payment_frequency=freq,
                total_emi=tot_emi
            )
            db.session.add(loan)
            commit_or_rollback()
            flash(f"Loan added for {party}.", "success")
            return redirect(url_for("loans_list"))

        # GET: build summary and list
        filter_type = request.args.get("type", "all")   # all / given / taken
        filter_status = request.args.get("status", "active")  # active / closed / all

        query = Loan.query
        if filter_type in ("given", "taken"):
            query = query.filter_by(loan_type=filter_type)

        loans = query.order_by(Loan.date_issued.desc()).all()

        if filter_status == "active":
            loans = [l for l in loans if not l.is_closed]
        elif filter_status == "closed":
            loans = [l for l in loans if l.is_closed]

        # Summary totals (all active loans)
        all_active = Loan.query.filter_by(is_closed=False).all()
        total_given_out = round(sum(l.outstanding() for l in all_active if l.loan_type == "given"), 2)
        total_taken_out = round(sum(l.outstanding() for l in all_active if l.loan_type == "taken"), 2)

        today = datetime.now().date().isoformat()
        clients = Client.query.filter_by(is_active=True).order_by(Client.name).all()
        return render_template(
            "loans.html",
            loans=loans,
            filter_type=filter_type,
            filter_status=filter_status,
            total_given_out=total_given_out,
            total_taken_out=total_taken_out,
            today=today,
            clients=clients,
        )

    @app.route("/loans/<int:loan_id>", methods=["GET"])
    def loan_detail(loan_id):
        loan = Loan.query.get_or_404(loan_id)
        # Build running balance for repayment table
        balance = loan.total_due()
        timeline = []
        for r in loan.repayments:
            balance = round(balance - r.amount, 2)
            timeline.append({"repayment": r, "balance": balance})
        today = datetime.now().date().isoformat()
        return render_template("loan_detail.html", loan=loan, timeline=timeline, today=today)

    @app.route("/loans/<int:loan_id>/repay", methods=["POST"])
    def loan_repay(loan_id):
        loan = Loan.query.get_or_404(loan_id)
        amount = _to_float(request.form.get("amount"), 0.0)
        date_str = request.form.get("date") or ""
        mode = (request.form.get("mode") or "").strip() or None
        notes = (request.form.get("notes") or "").strip() or None

        if amount <= 0:
            flash("Repayment amount must be > 0.", "warning")
            return redirect(url_for("loan_detail", loan_id=loan_id))
        try:
            rdate = _parse_date(date_str)
        except Exception:
            flash("Invalid date.", "danger")
            return redirect(url_for("loan_detail", loan_id=loan_id))

        rep = LoanRepayment(loan_id=loan_id, date=rdate, amount=amount, mode=mode, notes=notes)
        db.session.add(rep)
        
        # Add to Expense if loan is taken (we are paying money out)
        if loan.loan_type == 'taken':
            expense = Expense(
                date=rdate,
                category="Loan",
                description=f"EMI/Repayment: {loan.loan_name or loan.party_name} {notes or ''}".strip(),
                amount=amount,
                mode=mode,
                loan_id=loan_id,
                is_given=False
            )
            db.session.add(expense)
            
        # Auto-close if fully repaid (flush first so loan.repayments includes rep without double-counting)
        db.session.flush()
        if loan.total_repaid() >= loan.total_due():
            loan.is_closed = True
        commit_or_rollback()
        flash(f"Repayment of ₹{amount:,.2f} recorded.", "success")
        return redirect(url_for("loan_detail", loan_id=loan_id))

    @app.route("/loans/edit/<int:loan_id>", methods=["POST"])
    def loan_edit(loan_id):
        loan = Loan.query.get_or_404(loan_id)
        loan.loan_name = (request.form.get("loan_name") or "").strip()
        loan.loan_type = request.form.get("loan_type")
        loan.party_name = request.form.get("party_name")
        loan.principal = float(request.form.get("principal") or 0)
        loan.interest_rate = float(request.form.get("interest_rate") or 0)
        is_emi = request.form.get("is_emi_based") == "on"
        loan.payment_frequency = "monthly" if is_emi else "one_time"
        
        date_issued_str = request.form.get("date_issued")
        if date_issued_str:
            loan.date_issued = datetime.strptime(date_issued_str, '%Y-%m-%d')
            
        due_date_str = request.form.get("due_date")
        if due_date_str:
            loan.due_date = datetime.strptime(due_date_str, '%Y-%m-%d')
        else:
            loan.due_date = None
            
        if loan.payment_frequency == 'monthly' and loan.due_date and loan.date_issued:
            loan.total_emi = (loan.due_date.year - loan.date_issued.year) * 12 + loan.due_date.month - loan.date_issued.month
            if loan.total_emi < 0:
                loan.total_emi = 0
        else:
            loan.total_emi = 0
        loan.notes = request.form.get("notes")
        db.session.commit()
        flash("Loan updated successfully", "success")
        return redirect(url_for('loans_list'))

    @app.route("/loans/<int:loan_id>/close", methods=["POST"])
    def loan_close(loan_id):
        loan = Loan.query.get_or_404(loan_id)
        loan.is_closed = True
        commit_or_rollback()
        flash("Loan marked as closed.", "success")
        return redirect(url_for("loan_detail", loan_id=loan_id))

    @app.route("/loans/<int:loan_id>/reopen", methods=["POST"])
    def loan_reopen(loan_id):
        loan = Loan.query.get_or_404(loan_id)
        loan.is_closed = False
        commit_or_rollback()
        flash("Loan reopened.", "success")
        return redirect(url_for("loan_detail", loan_id=loan_id))

    @app.route("/loans/<int:loan_id>/delete", methods=["POST"])
    def loan_delete(loan_id):
        loan = Loan.query.get_or_404(loan_id)
        db.session.delete(loan)
        commit_or_rollback()
        flash("Loan deleted.", "info")
        return redirect(url_for("loans_list"))

    @app.route("/loans/<int:loan_id>/repayments/<int:rep_id>/delete", methods=["POST"])
    def loan_repayment_delete(loan_id, rep_id):
        rep = LoanRepayment.query.get_or_404(rep_id)
        db.session.delete(rep)
        # Re-open if was auto-closed
        loan = Loan.query.get_or_404(loan_id)
        loan.is_closed = False
        commit_or_rollback()
        flash("Repayment deleted.", "info")
        return redirect(url_for("loan_detail", loan_id=loan_id))

    @app.route("/reports/price-trend")
    def price_trend_report():
        products = Product.query.order_by(Product.name).all()
        clients = Client.query.filter_by(is_active=True).order_by(Client.name).all()
        # Get distinct vendor names from Purchases
        vendors = db.session.query(Purchase.vendor_name).distinct().all()
        vendor_list = [v[0] for v in vendors if v[0]]
        return render_template("price_trend.html", 
                               products=products, 
                               clients=clients, 
                               vendors=sorted(vendor_list))

    @app.route("/api/reports/price-history")
    def price_history_api():
        product_id = request.args.get("product_id", type=int)
        client_id = request.args.get("client_id", type=int)
        vendor_name = request.args.get("vendor_name")

        if not product_id:
            return jsonify([])

        # 1. Fetch Sales
        sales_query = db.session.query(SaleItem, Sale).join(Sale).filter(SaleItem.product_id == product_id)
        if client_id:
            client = Client.query.get(client_id)
            if client:
                sales_query = sales_query.filter(Sale.client_name == client.name)
        
        sales_data = sales_query.order_by(Sale.date.desc()).limit(10).all()

        # 2. Fetch Purchases
        purchase_query = db.session.query(PurchaseItem, Purchase).join(Purchase).filter(PurchaseItem.product_id == product_id)
        if vendor_name:
            purchase_query = purchase_query.filter(Purchase.vendor_name == vendor_name)
        
        purchase_data = purchase_query.order_by(Purchase.date.desc()).limit(10).all()

        # 3. Combine and Format
        results = []
        for item, sale in sales_data:
            results.append({
                "id": sale.id,
                "date": sale.date.isoformat(),
                "rate": item.selling_rate_per_kg or 0.0,
                "cp": item.cost_rate_per_kg or 0.0,
                "qty": sale_item_actual_kg(item),
                "type": "sale",
                "party": sale.client_name
            })
        
        for item, pur in purchase_data:
            results.append({
                "id": pur.id,
                "date": pur.date.isoformat(),
                "rate": item.rate_per_kg or 0.0,
                "cp": item.rate_per_kg or 0.0,
                "qty": item.quantity_kg,
                "type": "purchase",
                "party": pur.vendor_name
            })

        return jsonify(results)


    @app.route("/cash-ledger")
    def cash_ledger():
        month_filter = (request.args.get("month") or "").strip()
        type_filter = (request.args.get("type") or "").strip()
        sort_order = (request.args.get("sort") or "desc").strip().lower()
        if sort_order not in ("asc", "desc"):
            sort_order = "desc"

        all_items = CashLedger.query.all()
        # True chronological order: oldest date first; within the same date, Received before Used, then entry order (id asc)
        all_items.sort(key=lambda x: (x.date or date.min, 0 if x.transaction_type == 'Received' else 1, x.id))

        total_received = round(sum((item.amount or 0.0) for item in all_items if item.transaction_type == 'Received'), 2)
        total_used = round(sum((item.amount or 0.0) for item in all_items if item.transaction_type == 'Used'), 2)
        running_balance = round(total_received - total_used, 2)

        # Compute exact running balance after every transaction
        bal = 0.0
        item_balances = {}
        for item in all_items:
            if item.transaction_type == 'Received':
                bal = round(bal + (item.amount or 0.0), 2)
            else:
                bal = round(bal - (item.amount or 0.0), 2)
            item_balances[item.id] = bal

        # Group chronologically by date with daily Opening / Received / Used / Closing summaries
        from collections import OrderedDict
        grouped = OrderedDict()
        for item in all_items:
            d = item.date
            if d not in grouped:
                grouped[d] = []
            grouped[d].append(item)

        date_groups = []
        displayed_items = []
        filtered_received = 0.0
        filtered_used = 0.0

        for d, day_items in grouped.items():
            if month_filter and (not d or d.strftime("%Y-%m") != month_filter):
                continue

            day_rec = round(sum((x.amount or 0.0) for x in day_items if x.transaction_type == 'Received'), 2)
            day_used = round(sum((x.amount or 0.0) for x in day_items if x.transaction_type == 'Used'), 2)
            closing_bal = item_balances[day_items[-1].id]
            opening_bal = round(closing_bal - day_rec + day_used, 2)

            if type_filter in ("Received", "Used"):
                visible_day_items = [x for x in day_items if x.transaction_type == type_filter]
            else:
                visible_day_items = day_items

            if not visible_day_items:
                continue

            filtered_received = round(filtered_received + sum((x.amount or 0.0) for x in visible_day_items if x.transaction_type == 'Received'), 2)
            filtered_used = round(filtered_used + sum((x.amount or 0.0) for x in visible_day_items if x.transaction_type == 'Used'), 2)

            entries = [
                {"item": x, "balance": item_balances[x.id]}
                for x in visible_day_items
            ]
            date_groups.append({
                "date": d,
                "opening_balance": opening_bal,
                "day_received": day_rec,
                "day_used": day_used,
                "closing_balance": closing_bal,
                "entries": entries,
            })
            displayed_items.extend(visible_day_items)

        if sort_order == "desc":
            date_groups.reverse()

        clients = Client.query.filter_by(is_active=True).order_by(Client.name).all()
        categories = ExpenseCategory.query.order_by(ExpenseCategory.name).all()
        employees = Employee.query.order_by(Employee.name).all()
        pending_expenses = Expense.query.filter_by(is_given=False).order_by(Expense.date.desc(), Expense.id.desc()).all()
        today = datetime.now().strftime("%Y-%m-%d")
        date_groups_page, pagination = paginate_items(date_groups)
        return render_template(
            "cash_ledger.html",
            ledger_items=displayed_items,
            date_groups=date_groups_page,
            pagination=pagination,
            running_balance=running_balance,
            total_received=total_received,
            total_used=total_used,
            filtered_received=filtered_received,
            filtered_used=filtered_used,
            month_filter=month_filter,
            type_filter=type_filter,
            sort_order=sort_order,
            clients=clients,
            categories=categories,
            employees=employees,
            pending_expenses=pending_expenses,
            today=today
        )

    @app.route("/cash-ledger/add", methods=["POST"])
    def cash_ledger_add():
        transaction_type = request.form.get("transaction_type")
        date_str = request.form.get("date")
        amount = float(request.form.get("amount", 0))
        notes = request.form.get("notes")
        
        entry_date = datetime.strptime(date_str, "%Y-%m-%d").date() if date_str else datetime.now().date()
        
        new_entry = CashLedger(
            date=entry_date,
            transaction_type=transaction_type,
            amount=amount,
            notes=notes
        )
        flash_msg = "Cash transaction added successfully."
        if transaction_type == "Received":
            new_entry.client_name = request.form.get("client_name")
        else:
            category = request.form.get("category")
            new_entry.category = category
            employee_id_raw = request.form.get("employee_id")
            new_entry.employee_id = int(employee_id_raw) if employee_id_raw else None

            pending_expense_id_raw = (request.form.get("pending_expense_id") or "").strip()
            pending_exp = None
            if pending_expense_id_raw:
                try:
                    pending_exp = Expense.query.get(int(pending_expense_id_raw))
                except ValueError:
                    pending_exp = None

            if pending_exp and not pending_exp.is_given:
                if amount <= 0 or amount > round(pending_exp.amount, 2) + 0.001:
                    flash(f"Amount must be between ₹0.01 and pending ₹{pending_exp.amount:,.2f}.", "danger")
                    return redirect(url_for("cash_ledger"))

                new_entry.category = new_entry.category or pending_exp.category
                if not new_entry.employee_id and pending_exp.employee_id:
                    new_entry.employee_id = pending_exp.employee_id
                if not new_entry.notes:
                    new_entry.notes = pending_exp.description or pending_exp.category

                remaining = round(pending_exp.amount - amount, 2)
                if remaining <= 0.01:
                    pending_exp.is_given = True
                    pending_exp.mode = "Cash"
                    new_entry.expense_id = pending_exp.id
                    flash_msg = f"Cash Used ₹{amount:,.2f} recorded & pending expense marked as Given."
                else:
                    pending_exp.amount = remaining
                    base_desc = pending_exp.description or pending_exp.category
                    paid_exp = Expense(
                        date=pending_exp.date or entry_date,
                        category=pending_exp.category,
                        employee_id=pending_exp.employee_id,
                        loan_id=pending_exp.loan_id,
                        description=f"{base_desc} (Partial - Cash)"[:300],
                        amount=round(amount, 2),
                        mode="Cash",
                        is_given=True,
                    )
                    db.session.add(paid_exp)
                    db.session.flush()
                    new_entry.expense_id = paid_exp.id
                    flash_msg = f"Cash Used ₹{amount:,.2f} recorded as Partial Payment. Remaining Not Given: ₹{remaining:,.2f}."
            elif request.form.get("add_to_expense") == "on":
                desc = f"Cash: {notes or 'Cash Usage'}"
                e = Expense(
                    date=entry_date,
                    category=category,
                    description=desc,
                    amount=amount,
                    mode="Cash",
                    employee_id=new_entry.employee_id,
                    is_given=True  # Cash added from here to expense is auto marked as paid
                )
                db.session.add(e)
                db.session.flush()
                new_entry.expense_id = e.id

        db.session.add(new_entry)
        db.session.commit()
        flash(flash_msg, "success")
        return redirect(url_for("cash_ledger"))

    @app.route("/cash-ledger/copy/<int:item_id>", methods=["POST"])
    def cash_ledger_copy(item_id):
        item = CashLedger.query.get_or_404(item_id)
        if item.transaction_type == "Used":
            # Check if linked expense already exists
            existing_expense = Expense.query.get(item.expense_id) if item.expense_id else None
            if not existing_expense:
                e = Expense(
                    date=item.date,
                    category=item.category or "Miscellaneous",
                    description=f"Cash: {item.notes or 'Cash Usage'}",
                    amount=item.amount,
                    mode="Cash",
                    employee_id=item.employee_id,
                    is_given=True  # Auto marked as paid/given
                )
                db.session.add(e)
                db.session.flush()
                item.expense_id = e.id
                db.session.commit()
                flash("Copied cash transaction to Expenses (marked as Paid).", "success")
            else:
                flash("This transaction is already copied to Expenses.", "info")
        return redirect(url_for("cash_ledger"))

    @app.route("/cash-ledger/uncopy/<int:item_id>", methods=["POST"])
    def cash_ledger_uncopy(item_id):
        item = CashLedger.query.get_or_404(item_id)
        if item.expense_id:
            e = Expense.query.get(item.expense_id)
            if e:
                db.session.delete(e)
            item.expense_id = None
            db.session.commit()
            flash("Removed cash transaction from Expenses.", "success")
        return redirect(url_for("cash_ledger"))

    @app.route("/cash-ledger/delete/<int:item_id>", methods=["POST"])
    def cash_ledger_delete(item_id):
        item = CashLedger.query.get_or_404(item_id)
        if item.expense_id:
            e = Expense.query.get(item.expense_id)
            if e:
                db.session.delete(e)
        db.session.delete(item)
        db.session.commit()
        flash("Cash transaction deleted.", "info")
        return redirect(url_for("cash_ledger"))

    @app.route("/cash-ledger/edit/<int:item_id>", methods=["POST"])
    def cash_ledger_edit(item_id):
        item = CashLedger.query.get_or_404(item_id)
        
        date_str = request.form.get("date")
        amount = float(request.form.get("amount", 0))
        notes = request.form.get("notes")
        
        if date_str:
            item.date = datetime.strptime(date_str, "%Y-%m-%d").date()
        
        item.amount = amount
        item.notes = notes
        
        if item.transaction_type == "Received":
            item.client_name = request.form.get("client_name")
            item.category = None
            item.employee_id = None
        else:
            item.category = request.form.get("category")
            employee_id_raw = request.form.get("employee_id")
            item.employee_id = int(employee_id_raw) if employee_id_raw else None
            
            # Sync with linked Expense if it exists
            if item.expense_id:
                e = Expense.query.get(item.expense_id)
                if e:
                    e.date = item.date
                    e.category = item.category
                    e.amount = item.amount
                    e.employee_id = item.employee_id
                    e.description = f"Cash: {item.notes or 'Cash Usage'}"
            
        db.session.commit()
        flash("Cash transaction updated.", "success")
        return redirect(url_for("cash_ledger"))


    @app.route("/reports/party-trends")
    def party_trends():
        active_trends, dormant_trends = compute_party_trends()
        due_count = sum(1 for t in active_trends if t["status"] in ("Overdue", "Due Soon") and not t["is_snoozed"])
        muted_clients = Client.query.filter_by(is_active=True, is_client=True, followup_muted=True).order_by(Client.name.asc()).all()
        tg_token = _get_app_setting("telegram_bot_token", "")
        tg_chat_id = _get_app_setting("telegram_chat_id", "")
        return render_template(
            "party_trends.html",
            trends=active_trends,
            dormant_trends=dormant_trends,
            muted_clients=muted_clients,
            due_count=due_count,
            tg_token=tg_token,
            tg_chat_id=tg_chat_id,
        )

    @app.route("/reports/party-trends/client/<int:client_id>/mute", methods=["POST"])
    def party_trends_mute(client_id):
        client = Client.query.get_or_404(client_id)
        mute_flag = (request.form.get("mute") or "1").strip() == "1"
        client.followup_muted = mute_flag
        if mute_flag:
            client.followup_snooze_until = None
            flash(f"Muted {client.name} permanently from follow-ups and Telegram alerts.", "info")
        else:
            flash(f"Unmuted {client.name} — back in follow-up tracking.", "success")
        db.session.commit()
        return redirect(url_for("party_trends"))

    @app.route("/reports/party-trends/client/<int:client_id>/cycle", methods=["POST"])
    def party_trends_set_cycle(client_id):
        client = Client.query.get_or_404(client_id)
        raw = (request.form.get("custom_cycle") or "").strip()
        if not raw:
            client.custom_order_cycle_days = None
            flash(f"Reset {client.name} to auto-calculated order cycle.", "success")
        else:
            days = _to_int(raw, 0)
            if days <= 0:
                flash("Custom cycle must be at least 1 day.", "danger")
                return redirect(url_for("party_trends"))
            client.custom_order_cycle_days = days
            flash(f"Set custom order cycle for {client.name} to {days} days.", "success")
        db.session.commit()
        return redirect(url_for("party_trends"))

    @app.route("/reports/party-trends/client/<int:client_id>/snooze", methods=["POST"])
    def party_trends_snooze(client_id):
        client = Client.query.get_or_404(client_id)
        days = _to_int(request.form.get("days"), 3)
        today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        if days <= 0:
            client.followup_snooze_until = None
            flash(f"Cleared follow-up snooze for {client.name}.", "success")
        else:
            client.followup_snooze_until = today_ist + timedelta(days=days)
            flash(f"Marked {client.name} as followed up (snoozed for {days} days).", "success")
        db.session.commit()
        return redirect(url_for("party_trends"))

    @app.route("/reports/party-trends/telegram/settings", methods=["POST"])
    def party_trends_telegram_settings():
        token = (request.form.get("telegram_bot_token") or "").strip()
        chat_id = (request.form.get("telegram_chat_id") or "").strip()
        _set_app_setting("telegram_bot_token", token)
        _set_app_setting("telegram_chat_id", chat_id)
        db.session.commit()
        flash("Telegram settings saved.", "success")
        return redirect(url_for("party_trends"))

    @app.route("/reports/party-trends/telegram/detect", methods=["POST"])
    def party_trends_telegram_detect():
        token = (request.form.get("telegram_bot_token") or "").strip() or _get_app_setting("telegram_bot_token", "")
        if not token:
            return jsonify({"ok": False, "error": "Enter your Bot Token first."}), 400
        try:
            import urllib.request
            import json as _json
            url = f"https://api.telegram.org/bot{token}/getUpdates?limit=25"
            with urllib.request.urlopen(url, timeout=10) as resp:
                data = _json.loads(resp.read().decode("utf-8"))
            if not data.get("ok"):
                return jsonify({"ok": False, "error": data.get("description", "Telegram API error")}), 400
            chats = {}
            for upd in data.get("result", []):
                msg = upd.get("message") or upd.get("my_chat_member") or upd.get("channel_post") or {}
                chat = msg.get("chat") or {}
                cid = chat.get("id")
                if cid is not None:
                    title = chat.get("title") or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")])) or str(cid)
                    chats[str(cid)] = {"id": str(cid), "title": title, "type": chat.get("type", "")}
            if not chats:
                return jsonify({"ok": False, "error": "No recent chats found. Send a message (like 'hi') in your group or to the bot, then click Detect again."})
            return jsonify({"ok": True, "chats": list(chats.values())})
        except Exception as exc:
            return jsonify({"ok": False, "error": str(exc)}), 500

    @app.route("/reports/party-trends/telegram/send-now", methods=["POST"])
    def party_trends_telegram_send_now():
        ok, msg = send_telegram_followup_digest(force_send=True)
        flash(msg, "success" if ok else "danger")
        return redirect(url_for("party_trends"))

    @app.route("/twilio-test", methods=["GET", "POST"])
    def twilio_test():
        if request.method == "POST":
            account_sid = request.form.get("account_sid")
            auth_token = request.form.get("auth_token")
            from_number = request.form.get("from_number").strip()
            to_number = request.form.get("to_number").strip()
            message = request.form.get("message")
            
            if not from_number.startswith("whatsapp:"):
                from_number = f"whatsapp:{from_number}"
            if not to_number.startswith("whatsapp:"):
                to_number = f"whatsapp:{to_number}"
            
            try:
                from twilio.rest import Client as TwilioClient
                client = TwilioClient(account_sid, auth_token)
                
                msg = client.messages.create(
                    from_=from_number,
                    body=message,
                    to=to_number
                )
                flash(f"Success! Message queued with SID: {msg.sid}", "success")
            except Exception as e:
                flash(f"Twilio Error: {str(e)}", "danger")
                
            return redirect(url_for("twilio_test"))
            
        return render_template("twilio_test.html")

    # -------------------------------------------------------------------------
    # CA Login (Read-Only Tax Invoices Portal)
    # -------------------------------------------------------------------------
    @app.route("/invoices/login", methods=["GET", "POST"])
    def invoices_login():
        if session.get("user"):
            return redirect(url_for("invoices_list"))
        if request.method == "POST":
            password = (request.form.get("password") or "").strip()
            ca_pw = os.environ.get("CA_PASSWORD") or _get_app_setting("auth_ca_password", "ca123")
            if password == ca_pw:
                session.permanent = True
                session["user_role"] = "ca"
                return redirect(url_for("invoices_list"))
            flash("Invalid CA password.", "danger")
        return render_template("login.html", is_invoice_portal=True, next_url="")

    # -------------------------------------------------------------------------
    # Independent Tax Invoice Module (Tally-style Print + PDF, CA Read-Only)
    # -------------------------------------------------------------------------
    @app.route("/invoices")
    def invoices_list():
        month_filter = (request.args.get("month") or "").strip()
        from_date = (request.args.get("from_date") or "").strip()
        to_date = (request.args.get("to_date") or "").strip()
        buyer_filter = (request.args.get("buyer") or "").strip()
        status_filter = (request.args.get("status") or "").strip()
        tax_type_filter = (request.args.get("tax_type") or "").strip()
        product_filter = (request.args.get("product") or "").strip()
        sale_sync_filter = (request.args.get("sale_sync") or "").strip()
        q = (request.args.get("q") or "").strip()
        is_admin = bool(session.get("user"))

        query = TaxInvoice.query
        if month_filter and not (from_date or to_date):
            try:
                yr, mo = map(int, month_filter.split("-"))
                m_start = date(yr, mo, 1)
                m_end = date(yr + 1, 1, 1) if mo == 12 else date(yr, mo + 1, 1)
                query = query.filter(TaxInvoice.invoice_date >= m_start, TaxInvoice.invoice_date < m_end)
            except Exception:
                pass
        if from_date:
            try:
                query = query.filter(TaxInvoice.invoice_date >= _parse_date(from_date))
            except Exception:
                pass
        if to_date:
            try:
                query = query.filter(TaxInvoice.invoice_date <= _parse_date(to_date))
            except Exception:
                pass
        if buyer_filter:
            query = query.filter(TaxInvoice.buyer_name == buyer_filter)
        if status_filter == "active":
            query = query.filter(TaxInvoice.is_cancelled == False)
        elif status_filter == "cancelled":
            query = query.filter(TaxInvoice.is_cancelled == True)
        if tax_type_filter in ("cgst_sgst", "igst"):
            query = query.filter(TaxInvoice.tax_type == tax_type_filter)
        if product_filter:
            query = query.filter(TaxInvoice.items.any(TaxInvoiceItem.description == product_filter))
        if is_admin:
            if sale_sync_filter == "copied":
                query = query.filter(TaxInvoice.linked_sale_id.isnot(None))
            elif sale_sync_filter == "not_copied":
                query = query.filter(TaxInvoice.linked_sale_id.is_(None), TaxInvoice.is_cancelled == False)
        if q:
            like = f"%{q}%"
            query = query.filter(
                db.or_(
                    TaxInvoice.invoice_no.ilike(like),
                    TaxInvoice.buyer_name.ilike(like),
                    TaxInvoice.buyer_gstin.ilike(like),
                    TaxInvoice.consignee_name.ilike(like),
                    TaxInvoice.eway_bill_no.ilike(like),
                )
            )

        invoices = query.order_by(TaxInvoice.invoice_date.desc(), TaxInvoice.id.desc()).all()
        # Auto-clean any stale linked_sale_id where the Sale was already deleted
        linked_ids = [i.linked_sale_id for i in invoices if i.linked_sale_id]
        if linked_ids:
            existing_sale_ids = {s_id for (s_id,) in db.session.query(Sale.id).filter(Sale.id.in_(linked_ids)).all()}
            cleaned = False
            for inv_item in invoices:
                if inv_item.linked_sale_id and inv_item.linked_sale_id not in existing_sale_ids:
                    inv_item.linked_sale_id = None
                    cleaned = True
            if cleaned:
                db.session.commit()
        total_amount = round(sum((i.grand_total or 0.0) for i in invoices if not i.is_cancelled), 2)
        invoices_page, pagination = paginate_items(invoices)

        buyer_choices = sorted({
            r[0] for r in db.session.query(TaxInvoice.buyer_name).distinct().all()
            if r[0] and r[0] != "CANCELLED"
        }, key=str.lower)
        product_choices = sorted({
            r[0] for r in db.session.query(TaxInvoiceItem.description).distinct().all()
            if r[0]
        }, key=str.lower)

        unlinked_sales = []
        if is_admin:
            all_linked_sale_ids = {
                s_id for (s_id,) in db.session.query(TaxInvoice.linked_sale_id)
                .filter(TaxInvoice.linked_sale_id.isnot(None)).all()
            }
            q_sales = Sale.query.order_by(Sale.date.desc(), Sale.id.desc())
            if all_linked_sale_ids:
                q_sales = q_sales.filter(~Sale.id.in_(all_linked_sale_ids))
            unlinked_sales = q_sales.limit(300).all()

        return render_template(
            "invoices_list.html",
            invoices=invoices_page,
            pagination=pagination,
            month_filter=month_filter,
            from_date=from_date,
            to_date=to_date,
            buyer_filter=buyer_filter,
            status_filter=status_filter,
            tax_type_filter=tax_type_filter,
            product_filter=product_filter,
            sale_sync_filter=sale_sync_filter,
            q=q,
            buyer_choices=buyer_choices,
            product_choices=product_choices,
            total_amount=total_amount,
            fmt_inr=format_indian_number,
            is_admin=is_admin,
            unlinked_sales=unlinked_sales,
            profile=_get_invoice_profile(),
            admin_pw_set=bool(_get_app_setting("auth_admin_password", "")),
            ca_pw_set=bool(_get_app_setting("auth_ca_password", "")),
        )

    @app.route("/invoices/<int:inv_id>/link-sale", methods=["POST"])
    def invoice_link_sale(inv_id):
        if session.get("user_role") == "ca":
            flash("Read-only access.", "warning")
            return redirect(url_for("invoices_list"))

        inv = TaxInvoice.query.get_or_404(inv_id)
        sale_id_raw = (request.form.get("sale_id") or "").strip()
        if not sale_id_raw:
            inv.linked_sale_id = None
            db.session.commit()
            flash(f"Unlinked Sale from invoice {inv.invoice_no}.", "info")
            return redirect(request.referrer or url_for("invoices_list"))

        try:
            sale_id = int(sale_id_raw)
        except ValueError:
            flash("Invalid Sale selected.", "danger")
            return redirect(request.referrer or url_for("invoices_list"))

        sale = Sale.query.get(sale_id)
        if not sale:
            flash(f"Sale #{sale_id} not found.", "danger")
            return redirect(request.referrer or url_for("invoices_list"))

        inv.linked_sale_id = sale.id
        db.session.commit()
        flash(f"Mapped invoice {inv.invoice_no} to Sale #{sale.id} ({sale.client_name}).", "success")
        return redirect(request.referrer or url_for("invoices_list"))

    @app.route("/invoices/new", methods=["GET", "POST"])
    @app.route("/invoices/<int:inv_id>/edit", methods=["GET", "POST"])
    def invoice_form(inv_id=None):
        inv = TaxInvoice.query.get_or_404(inv_id) if inv_id else None
        clients = Client.query.filter_by(is_active=True, is_client=True).order_by(Client.name.asc()).all()
        products = Product.query.order_by(Product.name.asc()).all()
        today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        profile = _get_invoice_profile()

        if request.method == "POST":
            try:
                inv_no = (request.form.get("invoice_no") or "").strip()
                inv_date = _parse_date(request.form.get("invoice_date") or "")
                if not inv_no:
                    raise ValueError("Invoice No. is required.")

                dup = TaxInvoice.query.filter(TaxInvoice.invoice_no == inv_no)
                if inv:
                    dup = dup.filter(TaxInvoice.id != inv.id)
                if dup.first():
                    raise ValueError(f"Invoice No. '{inv_no}' already exists.")

                if not inv:
                    inv = TaxInvoice(invoice_no=inv_no, invoice_date=inv_date)
                    db.session.add(inv)
                else:
                    inv.invoice_no = inv_no
                    inv.invoice_date = inv_date

                inv.eway_bill_no = (request.form.get("eway_bill_no") or "").strip()
                inv.delivery_note = (request.form.get("delivery_note") or "").strip()
                inv.mode_terms_payment = (request.form.get("mode_terms_payment") or "").strip()
                inv.reference_no_date = (request.form.get("reference_no_date") or "").strip()
                inv.other_references = (request.form.get("other_references") or "").strip()
                inv.buyers_order_no = (request.form.get("buyers_order_no") or "").strip()
                inv.buyers_order_date = (request.form.get("buyers_order_date") or "").strip()
                inv.dispatch_doc_no = (request.form.get("dispatch_doc_no") or "").strip()
                inv.delivery_note_date = (request.form.get("delivery_note_date") or "").strip()
                inv.dispatched_through = (request.form.get("dispatched_through") or "").strip()
                inv.destination = (request.form.get("destination") or "").strip()
                inv.lr_rr_no = (request.form.get("lr_rr_no") or "").strip()
                inv.motor_vehicle_no = (request.form.get("motor_vehicle_no") or "").strip()
                inv.terms_of_delivery = (request.form.get("terms_of_delivery") or "").strip()

                inv.buyer_name = (request.form.get("buyer_name") or "").strip()
                inv.buyer_address = (request.form.get("buyer_address") or "").strip()
                inv.buyer_gstin = (request.form.get("buyer_gstin") or "").strip().upper()
                inv.buyer_state = (request.form.get("buyer_state") or "").strip()
                inv.buyer_state_code = (request.form.get("buyer_state_code") or "").strip()
                inv.place_of_supply = (request.form.get("place_of_supply") or inv.buyer_state or "").strip()

                same_as_buyer = request.form.get("same_as_buyer") == "on"
                if same_as_buyer:
                    inv.consignee_name = inv.buyer_name
                    inv.consignee_address = inv.buyer_address
                    inv.consignee_gstin = inv.buyer_gstin
                    inv.consignee_state = inv.buyer_state
                    inv.consignee_state_code = inv.buyer_state_code
                else:
                    inv.consignee_name = (request.form.get("consignee_name") or "").strip() or inv.buyer_name
                    inv.consignee_address = (request.form.get("consignee_address") or "").strip()
                    inv.consignee_gstin = (request.form.get("consignee_gstin") or "").strip().upper()
                    inv.consignee_state = (request.form.get("consignee_state") or "").strip()
                    inv.consignee_state_code = (request.form.get("consignee_state_code") or "").strip()

                is_cancelled_flag = request.form.get("is_cancelled") == "on"
                cancel_reason = (request.form.get("cancel_reason") or "").strip()[:300]
                if is_cancelled_flag and not cancel_reason:
                    raise ValueError("Cancel Reason is required when marking an invoice as Cancelled.")

                if not inv.buyer_name:
                    if is_cancelled_flag:
                        inv.buyer_name = "CANCELLED"
                        inv.consignee_name = "CANCELLED"
                    else:
                        raise ValueError("Buyer Name is required.")

                inv.is_cancelled = is_cancelled_flag
                inv.cancel_reason = cancel_reason if is_cancelled_flag else None

                tax_type = (request.form.get("tax_type") or "cgst_sgst").strip()
                inv.tax_type = "igst" if tax_type == "igst" else "cgst_sgst"
                inv.cgst_rate = _to_float(request.form.get("cgst_rate"), 9.0)
                inv.sgst_rate = _to_float(request.form.get("sgst_rate"), 9.0)
                inv.igst_rate = _to_float(request.form.get("igst_rate"), 18.0)

                db.session.flush()
                TaxInvoiceItem.query.filter_by(invoice_id=inv.id).delete()

                descs = request.form.getlist("item_desc[]")
                hsns = request.form.getlist("item_hsn[]")
                qtys = request.form.getlist("item_qty[]")
                rates = request.form.getlist("item_rate[]")
                units = request.form.getlist("item_unit[]")
                cost_rates = request.form.getlist("item_cost_rate[]")

                subtotal = 0.0
                total_qty = 0.0
                added = 0
                for i in range(len(descs)):
                    d = (descs[i] or "").strip()
                    if not d:
                        continue
                    q_val = _to_float(qtys[i] if i < len(qtys) else 0, 0.0)
                    r_val = _to_float(rates[i] if i < len(rates) else 0, 0.0)
                    u_val = (units[i] if i < len(units) else "KGS").strip() or "KGS"
                    h_val = (hsns[i] if i < len(hsns) else "").strip()
                    cr_raw = (cost_rates[i] if i < len(cost_rates) else "").strip()
                    cr_val = _to_float(cr_raw, 0.0) if cr_raw else None
                    amt = round(q_val * r_val, 2)
                    subtotal += amt
                    total_qty += q_val
                    db.session.add(TaxInvoiceItem(
                        invoice_id=inv.id,
                        description=d,
                        hsn_sac=h_val,
                        quantity=q_val,
                        rate=r_val,
                        unit=u_val,
                        amount=amt,
                        cost_rate=cr_val,
                    ))
                    added += 1

                if added == 0 and not is_cancelled_flag:
                    raise ValueError("Add at least one item line.")

                inv.subtotal = round(subtotal, 2)
                inv.total_qty = round(total_qty, 3)
                if inv.tax_type == "igst":
                    inv.cgst_amount = 0.0
                    inv.sgst_amount = 0.0
                    inv.igst_amount = round(inv.subtotal * (inv.igst_rate / 100.0), 2)
                else:
                    inv.cgst_amount = round(inv.subtotal * (inv.cgst_rate / 100.0), 2)
                    inv.sgst_amount = round(inv.subtotal * (inv.sgst_rate / 100.0), 2)
                    inv.igst_amount = 0.0

                pre_round = round(inv.subtotal + inv.cgst_amount + inv.sgst_amount + inv.igst_amount, 2)
                rounded_total = float(round(pre_round))
                inv.round_off = round(rounded_total - pre_round, 2)
                inv.grand_total = round(rounded_total, 2)

                copied_sale = None
                synced_sale = None
                if is_cancelled_flag:
                    # Never copy a cancelled invoice to Sales; remove any previously linked sale
                    if inv.linked_sale_id:
                        old_sale = Sale.query.get(inv.linked_sale_id)
                        if old_sale:
                            was_black = bool(old_sale.is_black) or (old_sale.sale_type == "black_bill")
                            for item in old_sale.items:
                                if item.product_id and item.quantity_kg:
                                    prod = Product.query.get(item.product_id)
                                    if prod:
                                        prod.change_stock(item.quantity_kg)
                                        adjust_batch_stock(item.product_id, item.cost_rate_per_kg or 0.0, item.quantity_kg)
                                        sync_product_total_stock(item.product_id)
                                        if not was_black:
                                            prod.change_white_stock(item.quantity_kg)
                            db.session.delete(old_sale)
                        inv.linked_sale_id = None
                elif inv.linked_sale_id:
                    synced_sale = _sync_invoice_to_linked_sale(inv)
                elif request.form.get("copy_to_sale") == "on":
                    copied_sale = _copy_invoice_to_sale(inv)

                db.session.commit()
                if is_cancelled_flag:
                    flash(f"Invoice {inv.invoice_no} saved as CANCELLED (number reserved).", "warning")
                elif copied_sale:
                    flash(f"Invoice {inv.invoice_no} saved and copied to Sales (Sale #{copied_sale.id}).", "success")
                elif synced_sale:
                    flash(f"Invoice {inv.invoice_no} updated and synced with Sale #{synced_sale.id}.", "success")
                else:
                    flash(f"Invoice {inv.invoice_no} saved.", "success")
                return redirect(url_for("invoices_list"))
            except Exception as exc:
                db.session.rollback()
                flash(f"Error saving invoice: {exc}", "danger")

        suggested_no = inv.invoice_no if inv else _suggest_next_invoice_no(today_ist)
        product_batches_map = {}
        for p in products:
            batches = [
                {"rate": round(b.rate or 0.0, 2), "qty": round(b.quantity_kg or 0.0, 2)}
                for b in sorted(p.batches, key=lambda x: (x.rate or 0.0))
                if (b.quantity_kg or 0.0) > 0
            ]
            product_batches_map[p.name] = {
                "physical": round(p.current_stock_kg or 0.0, 2),
                "white": round(p.white_stock_kg or 0.0, 2),
                "valuation_rate": round(p.valuation_rate or 0.0, 2),
                "batches": batches,
            }
        return render_template(
            "invoice_form.html",
            inv=inv,
            suggested_no=suggested_no,
            today_str=today_ist.strftime("%Y-%m-%d"),
            clients=clients,
            products=products,
            product_batches_map=product_batches_map,
            profile=profile,
            is_admin=True,
        )

    def _copy_invoice_to_sale(inv: TaxInvoice) -> Sale:
        """Create a White Bill Sale from a TaxInvoice and deduct physical + white stock."""
        gst_pct = inv.igst_rate if inv.tax_type == "igst" else (inv.cgst_rate + inv.sgst_rate)
        sale = Sale(
            date=inv.invoice_date,
            client_name=inv.buyer_name,
            freight=0.0,
            quantity_kg=inv.total_qty,
            sale_type="bill",
            is_black=False,
            gst_percent=0.0,
            subtotal=inv.subtotal,
            cgst_amount=inv.cgst_amount,
            sgst_amount=inv.sgst_amount,
            igst_amount=inv.igst_amount,
            misc_amount=0.0,
            grand_total=inv.grand_total,
        )
        db.session.add(sale)
        db.session.flush()

        for it in inv.items:
            prod = Product.query.filter_by(name=it.description).first()
            cost_rate = it.cost_rate if (it.cost_rate is not None and it.cost_rate > 0) else ((prod.valuation_rate or 0.0) if prod else 0.0)
            db.session.add(SaleItem(
                sale_id=sale.id,
                product_id=prod.id if prod else None,
                quantity_kg=it.quantity,
                cost_rate_per_kg=cost_rate,
                selling_rate_per_kg=it.rate,
                gst_percent=gst_pct,
            ))
            if prod and it.quantity:
                prod.change_stock(-it.quantity)
                adjust_batch_stock(prod.id, cost_rate, -it.quantity)
                sync_product_total_stock(prod.id)
                prod.change_white_stock(-it.quantity)

        inv.linked_sale_id = sale.id
        return sale

    def _sync_invoice_to_linked_sale(inv: TaxInvoice):
        """Update an already-linked Sale when its TaxInvoice is edited, reversing & re-applying stock."""
        if not inv.linked_sale_id:
            return None
        sale = Sale.query.get(inv.linked_sale_id)
        if not sale:
            inv.linked_sale_id = None
            return None

        old_is_black = bool(sale.is_black) or (sale.sale_type == "black_bill")
        for old_item in sale.items:
            if old_item.product_id and old_item.quantity_kg:
                prod = Product.query.get(old_item.product_id)
                if prod:
                    prod.change_stock(old_item.quantity_kg)
                    adjust_batch_stock(old_item.product_id, old_item.cost_rate_per_kg or 0.0, old_item.quantity_kg)
                    sync_product_total_stock(old_item.product_id)
                    if not old_is_black:
                        prod.change_white_stock(old_item.quantity_kg)

        SaleItem.query.filter_by(sale_id=sale.id).delete()

        gst_pct = inv.igst_rate if inv.tax_type == "igst" else (inv.cgst_rate + inv.sgst_rate)
        sale.date = inv.invoice_date
        sale.client_name = inv.buyer_name
        sale.quantity_kg = inv.total_qty
        sale.subtotal = inv.subtotal
        sale.cgst_amount = inv.cgst_amount
        sale.sgst_amount = inv.sgst_amount
        sale.igst_amount = inv.igst_amount
        sale.grand_total = inv.grand_total

        for it in inv.items:
            prod = Product.query.filter_by(name=it.description).first()
            cost_rate = it.cost_rate if (it.cost_rate is not None and it.cost_rate > 0) else ((prod.valuation_rate or 0.0) if prod else 0.0)
            db.session.add(SaleItem(
                sale_id=sale.id,
                product_id=prod.id if prod else None,
                quantity_kg=it.quantity,
                cost_rate_per_kg=cost_rate,
                selling_rate_per_kg=it.rate,
                gst_percent=gst_pct,
            ))
            if prod and it.quantity:
                prod.change_stock(-it.quantity)
                adjust_batch_stock(prod.id, cost_rate, -it.quantity)
                sync_product_total_stock(prod.id)
                if not old_is_black:
                    prod.change_white_stock(-it.quantity)

        return sale

    @app.route("/invoices/preview", methods=["POST"])
    def invoice_preview():
        from types import SimpleNamespace
        today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
        try:
            inv_date = _parse_date(request.form.get("invoice_date") or "")
        except Exception:
            inv_date = today_ist

        buyer_name = (request.form.get("buyer_name") or "").strip()
        buyer_address = (request.form.get("buyer_address") or "").strip()
        buyer_gstin = (request.form.get("buyer_gstin") or "").strip().upper()
        buyer_state = (request.form.get("buyer_state") or "").strip()
        buyer_state_code = (request.form.get("buyer_state_code") or "").strip()
        same_as_buyer = request.form.get("same_as_buyer") == "on"

        descs = request.form.getlist("item_desc[]")
        hsns = request.form.getlist("item_hsn[]")
        qtys = request.form.getlist("item_qty[]")
        rates = request.form.getlist("item_rate[]")
        units = request.form.getlist("item_unit[]")

        items = []
        subtotal = 0.0
        total_qty = 0.0
        for i in range(len(descs)):
            d = (descs[i] or "").strip()
            if not d:
                continue
            q_val = _to_float(qtys[i] if i < len(qtys) else 0, 0.0)
            r_val = _to_float(rates[i] if i < len(rates) else 0, 0.0)
            u_val = (units[i] if i < len(units) else "KGS").strip() or "KGS"
            h_val = (hsns[i] if i < len(hsns) else "").strip()
            amt = round(q_val * r_val, 2)
            subtotal += amt
            total_qty += q_val
            items.append(SimpleNamespace(description=d, hsn_sac=h_val, quantity=q_val, rate=r_val, unit=u_val, amount=amt))

        tax_type = "igst" if (request.form.get("tax_type") or "cgst_sgst").strip() == "igst" else "cgst_sgst"
        cgst_rate = _to_float(request.form.get("cgst_rate"), 9.0)
        sgst_rate = _to_float(request.form.get("sgst_rate"), 9.0)
        igst_rate = _to_float(request.form.get("igst_rate"), 18.0)
        subtotal = round(subtotal, 2)
        if tax_type == "igst":
            cgst_amt, sgst_amt, igst_amt = 0.0, 0.0, round(subtotal * (igst_rate / 100.0), 2)
        else:
            cgst_amt = round(subtotal * (cgst_rate / 100.0), 2)
            sgst_amt = round(subtotal * (sgst_rate / 100.0), 2)
            igst_amt = 0.0
        pre = round(subtotal + cgst_amt + sgst_amt + igst_amt, 2)
        grand = float(round(pre))
        round_off = round(grand - pre, 2)

        inv_ns = SimpleNamespace(
            id=None,
            linked_sale_id=None,
            is_cancelled=False,
            cancel_reason="",
            invoice_no=(request.form.get("invoice_no") or "PREVIEW").strip(),
            invoice_date=inv_date,
            eway_bill_no=(request.form.get("eway_bill_no") or "").strip(),
            delivery_note=(request.form.get("delivery_note") or "").strip(),
            mode_terms_payment=(request.form.get("mode_terms_payment") or "").strip(),
            reference_no_date=(request.form.get("reference_no_date") or "").strip(),
            other_references=(request.form.get("other_references") or "").strip(),
            buyers_order_no=(request.form.get("buyers_order_no") or "").strip(),
            buyers_order_date=(request.form.get("buyers_order_date") or "").strip(),
            dispatch_doc_no=(request.form.get("dispatch_doc_no") or "").strip(),
            delivery_note_date=(request.form.get("delivery_note_date") or "").strip(),
            dispatched_through=(request.form.get("dispatched_through") or "").strip(),
            destination=(request.form.get("destination") or "").strip(),
            lr_rr_no=(request.form.get("lr_rr_no") or "").strip(),
            motor_vehicle_no=(request.form.get("motor_vehicle_no") or "").strip(),
            terms_of_delivery=(request.form.get("terms_of_delivery") or "").strip(),
            buyer_name=buyer_name,
            buyer_address=buyer_address,
            buyer_gstin=buyer_gstin,
            buyer_state=buyer_state,
            buyer_state_code=buyer_state_code,
            place_of_supply=(request.form.get("place_of_supply") or buyer_state or "").strip(),
            consignee_name=buyer_name if same_as_buyer else ((request.form.get("consignee_name") or "").strip() or buyer_name),
            consignee_address=buyer_address if same_as_buyer else (request.form.get("consignee_address") or "").strip(),
            consignee_gstin=buyer_gstin if same_as_buyer else (request.form.get("consignee_gstin") or "").strip().upper(),
            consignee_state=buyer_state if same_as_buyer else (request.form.get("consignee_state") or "").strip(),
            consignee_state_code=buyer_state_code if same_as_buyer else (request.form.get("consignee_state_code") or "").strip(),
            tax_type=tax_type,
            cgst_rate=cgst_rate,
            sgst_rate=sgst_rate,
            igst_rate=igst_rate,
            subtotal=subtotal,
            cgst_amount=cgst_amt,
            sgst_amount=sgst_amt,
            igst_amount=igst_amt,
            round_off=round_off,
            grand_total=round(grand, 2),
            total_qty=round(total_qty, 3),
            items=items,
        )
        return render_template(
            "invoice_view.html",
            inv=inv_ns,
            profile=_get_invoice_profile(),
            fmt_inr=format_indian_number,
            amount_words=amount_to_indian_words(inv_ns.grand_total),
            is_admin=True,
            is_preview=True,
        )

    @app.route("/invoices/<int:inv_id>/copy-to-sale", methods=["POST"])
    def invoice_copy_to_sale(inv_id):
        inv = TaxInvoice.query.get_or_404(inv_id)
        if inv.linked_sale_id:
            flash(f"Invoice {inv.invoice_no} was already copied as Sale #{inv.linked_sale_id}.", "info")
        else:
            try:
                sale = _copy_invoice_to_sale(inv)
                db.session.commit()
                flash(f"Copied Invoice {inv.invoice_no} to Sales (Sale #{sale.id}).", "success")
            except Exception as exc:
                db.session.rollback()
                flash(f"Error copying to sale: {exc}", "danger")
        return redirect(request.referrer or url_for("invoices_list"))

    @app.route("/invoices/<int:inv_id>")
    def invoice_view(inv_id):
        inv = TaxInvoice.query.get_or_404(inv_id)
        if inv.linked_sale_id and not Sale.query.get(inv.linked_sale_id):
            inv.linked_sale_id = None
            db.session.commit()
        profile = _get_invoice_profile()
        return render_template(
            "invoice_view.html",
            inv=inv,
            profile=profile,
            fmt_inr=format_indian_number,
            amount_words=amount_to_indian_words(inv.grand_total),
            is_admin=bool(session.get("user")),
        )

    @app.route("/invoices/<int:inv_id>/cancel", methods=["POST"])
    def invoice_cancel(inv_id):
        inv = TaxInvoice.query.get_or_404(inv_id)
        reason = (request.form.get("cancel_reason") or "").strip()[:300]
        try:
            inv.is_cancelled = True
            inv.cancel_reason = reason or None
            # If copied to Sales, reverse stock and remove the linked sale
            if inv.linked_sale_id:
                sale = Sale.query.get(inv.linked_sale_id)
                if sale:
                    was_black = bool(sale.is_black) or (sale.sale_type == "black_bill")
                    for item in sale.items:
                        if item.product_id and item.quantity_kg:
                            prod = Product.query.get(item.product_id)
                            if prod:
                                prod.change_stock(item.quantity_kg)
                                adjust_batch_stock(item.product_id, item.cost_rate_per_kg or 0.0, item.quantity_kg)
                                sync_product_total_stock(item.product_id)
                                if not was_black:
                                    prod.change_white_stock(item.quantity_kg)
                    db.session.delete(sale)
                inv.linked_sale_id = None
            db.session.commit()
            flash(f"Invoice {inv.invoice_no} marked as CANCELLED (number reserved).", "warning")
        except Exception as exc:
            db.session.rollback()
            flash(f"Error cancelling invoice: {exc}", "danger")
        return redirect(request.referrer or url_for("invoices_list"))

    @app.route("/invoices/<int:inv_id>/restore", methods=["POST"])
    def invoice_restore(inv_id):
        inv = TaxInvoice.query.get_or_404(inv_id)
        inv.is_cancelled = False
        inv.cancel_reason = None
        db.session.commit()
        flash(f"Invoice {inv.invoice_no} restored to active.", "success")
        return redirect(request.referrer or url_for("invoices_list"))

    @app.route("/invoices/<int:inv_id>/delete", methods=["POST"])
    def invoice_delete(inv_id):
        inv = TaxInvoice.query.get_or_404(inv_id)
        no = inv.invoice_no
        db.session.delete(inv)
        db.session.commit()
        flash(f"Invoice {no} deleted.", "success")
        return redirect(url_for("invoices_list"))

    @app.route("/invoices/settings", methods=["POST"])
    def invoices_settings():
        profile = _get_invoice_profile()
        for k in DEFAULT_INVOICE_PROFILE.keys():
            if k in request.form:
                profile[k] = (request.form.get(k) or "").strip()
        _save_invoice_profile(profile)

        new_admin_pw = (request.form.get("new_admin_password") or "").strip()
        new_ca_pw = (request.form.get("new_ca_password") or "").strip()
        if new_admin_pw:
            _set_app_setting("auth_admin_password", new_admin_pw)
        if new_ca_pw:
            _set_app_setting("auth_ca_password", new_ca_pw)
        db.session.commit()
        flash("Invoice company profile & access settings saved.", "success")
        return redirect(url_for("invoices_list"))

    # -------------------------------------------------------------------------
    # Purchase Bills inside /invoices Portal (Admin uploads, CA read-only)
    # -------------------------------------------------------------------------
    def _purchase_bills_dir() -> str:
        d = os.path.join(app.instance_path, "purchase_bills")
        os.makedirs(d, exist_ok=True)
        return d

    @app.route("/invoices/purchases")
    def invoices_purchases_list():
        month_filter = (request.args.get("month") or "").strip()
        vendor_filter = (request.args.get("vendor") or "").strip()
        q = (request.args.get("q") or "").strip()

        query = PurchaseBill.query
        if month_filter:
            try:
                yr, mo = map(int, month_filter.split("-"))
                m_start = date(yr, mo, 1)
                m_end = date(yr + 1, 1, 1) if mo == 12 else date(yr, mo + 1, 1)
                query = query.filter(PurchaseBill.bill_date >= m_start, PurchaseBill.bill_date < m_end)
            except Exception:
                pass
        if vendor_filter:
            query = query.filter(PurchaseBill.vendor_name == vendor_filter)
        if q:
            like = f"%{q}%"
            query = query.filter(
                db.or_(
                    PurchaseBill.vendor_name.ilike(like),
                    PurchaseBill.invoice_no.ilike(like),
                    PurchaseBill.notes.ilike(like),
                )
            )

        bills = query.order_by(PurchaseBill.bill_date.desc(), PurchaseBill.id.desc()).all()
        total_amount = round(sum((b.grand_total or 0.0) for b in bills), 2)
        bills_page, pagination = paginate_items(bills)

        vendor_choices = sorted({
            r[0] for r in db.session.query(PurchaseBill.vendor_name).distinct().all() if r[0]
        }, key=str.lower)
        all_vendors = Client.query.filter_by(is_active=True).order_by(Client.name.asc()).all()
        today_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")

        return render_template(
            "invoices_purchases.html",
            bills=bills_page,
            pagination=pagination,
            month_filter=month_filter,
            vendor_filter=vendor_filter,
            q=q,
            vendor_choices=vendor_choices,
            all_vendors=all_vendors,
            total_amount=total_amount,
            today_str=today_str,
            fmt_inr=format_indian_number,
            is_admin=bool(session.get("user")),
        )

    @app.route("/invoices/purchases/upload", methods=["POST"])
    def invoices_purchases_upload():
        import uuid
        from werkzeug.utils import secure_filename

        try:
            bill_date = _parse_date(request.form.get("bill_date") or "")
            vendor_name = (request.form.get("vendor_name") or "").strip()
            invoice_no = (request.form.get("invoice_no") or "").strip()
            grand_total = _to_float(request.form.get("grand_total"), 0.0)
            notes = (request.form.get("notes") or "").strip()[:300]
            f = request.files.get("bill_file")
            if not vendor_name:
                raise ValueError("Vendor Name is required.")
            if not f or not f.filename:
                raise ValueError("Please attach a PDF or photo of the bill.")

            orig = secure_filename(f.filename)
            ext = os.path.splitext(orig)[1].lower() or ".pdf"
            if ext not in (".pdf", ".jpg", ".jpeg", ".png", ".webp"):
                raise ValueError("Only PDF, JPG, PNG, or WEBP files are allowed.")

            stored_name = f"{uuid.uuid4().hex}{ext}"
            save_path = os.path.join(_purchase_bills_dir(), stored_name)
            f.save(save_path)

            db.session.add(PurchaseBill(
                bill_date=bill_date,
                vendor_name=vendor_name,
                invoice_no=invoice_no or None,
                grand_total=round(grand_total, 2),
                filename=stored_name,
                original_name=orig,
                notes=notes or None,
            ))
            db.session.commit()
            flash(f"Purchase bill for {vendor_name} uploaded.", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Upload failed: {exc}", "danger")
        return redirect(url_for("invoices_purchases_list"))

    @app.route("/invoices/purchases/<int:bill_id>/file")
    def invoices_purchases_file(bill_id):
        from flask import send_from_directory
        bill = PurchaseBill.query.get_or_404(bill_id)
        as_download = request.args.get("download") == "1"
        dl_name = bill.original_name or bill.filename
        return send_from_directory(
            _purchase_bills_dir(),
            bill.filename,
            as_attachment=as_download,
            download_name=dl_name,
        )

    @app.route("/invoices/purchases/<int:bill_id>/delete", methods=["POST"])
    def invoices_purchases_delete(bill_id):
        bill = PurchaseBill.query.get_or_404(bill_id)
        fpath = os.path.join(_purchase_bills_dir(), bill.filename)
        try:
            if os.path.exists(fpath):
                os.remove(fpath)
        except Exception:
            pass
        db.session.delete(bill)
        db.session.commit()
        flash("Purchase bill deleted.", "info")
        return redirect(url_for("invoices_purchases_list"))

    # -------------------------------------------------------------------------
    # Cash Memo Module (Admin-only, PDF + Print)
    # -------------------------------------------------------------------------
    def _suggest_next_memo_no() -> str:
        existing = CashMemo.query.all()
        max_seq = 0
        for m in existing:
            no = (m.memo_no or "").strip()
            if no.upper().startswith("CM-"):
                tail = no[3:]
                if tail.isdigit():
                    max_seq = max(max_seq, int(tail))
        return f"CM-{max_seq + 1:03d}"

    @app.route("/cash-memos")
    def cash_memos_list():
        month_filter = (request.args.get("month") or "").strip()
        q = (request.args.get("q") or "").strip()
        query = CashMemo.query
        if month_filter:
            try:
                yr, mo = map(int, month_filter.split("-"))
                m_start = date(yr, mo, 1)
                m_end = date(yr + 1, 1, 1) if mo == 12 else date(yr, mo + 1, 1)
                query = query.filter(CashMemo.memo_date >= m_start, CashMemo.memo_date < m_end)
            except Exception:
                pass
        if q:
            like = f"%{q}%"
            query = query.filter(db.or_(CashMemo.memo_no.ilike(like), CashMemo.customer_name.ilike(like)))
        memos = query.order_by(CashMemo.memo_date.desc(), CashMemo.id.desc()).all()
        total_amount = round(sum((m.grand_total or 0.0) for m in memos), 2)
        memos_page, pagination = paginate_items(memos)
        return render_template(
            "cash_memos_list.html",
            memos=memos_page,
            pagination=pagination,
            month_filter=month_filter,
            q=q,
            total_amount=total_amount,
            fmt_inr=format_indian_number,
        )

    @app.route("/cash-memos/new", methods=["GET", "POST"])
    @app.route("/cash-memos/<int:memo_id>/edit", methods=["GET", "POST"])
    def cash_memo_form(memo_id=None):
        memo = CashMemo.query.get_or_404(memo_id) if memo_id else None
        clients = Client.query.filter_by(is_active=True, is_client=True).order_by(Client.name.asc()).all()
        products = Product.query.order_by(Product.name.asc()).all()
        today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()

        if request.method == "POST":
            try:
                memo_no = (request.form.get("memo_no") or "").strip()
                memo_date = _parse_date(request.form.get("memo_date") or "")
                customer_name = (request.form.get("customer_name") or "").strip()
                company_name = (request.form.get("company_name") or "MAYA CHEMICALS").strip() or "MAYA CHEMICALS"
                mobile = (request.form.get("mobile") or "8506807392").strip()
                if not customer_name:
                    raise ValueError("Customer Name is required.")

                if memo_no:
                    dup = CashMemo.query.filter(CashMemo.memo_no == memo_no)
                    if memo:
                        dup = dup.filter(CashMemo.id != memo.id)
                    if dup.first():
                        raise ValueError(f"Memo No. '{memo_no}' already exists.")

                if not memo:
                    memo = CashMemo(memo_no=memo_no or None, memo_date=memo_date)
                    db.session.add(memo)
                else:
                    memo.memo_no = memo_no or None
                    memo.memo_date = memo_date

                memo.customer_name = customer_name
                memo.company_name = company_name
                memo.mobile = mobile

                db.session.flush()
                CashMemoItem.query.filter_by(memo_id=memo.id).delete()

                item_dates = request.form.getlist("item_date[]")
                item_sale_ids = request.form.getlist("item_sale_id[]")
                parts = request.form.getlist("item_particulars[]")
                qtys = request.form.getlist("item_qty[]")
                rates = request.form.getlist("item_rate[]")
                grand = 0.0
                added = 0
                for i in range(len(parts)):
                    p_txt = (parts[i] or "").strip()
                    if not p_txt:
                        continue
                    d_str = (item_dates[i] if i < len(item_dates) else "").strip()
                    try:
                        i_date = datetime.strptime(d_str, "%Y-%m-%d").date() if d_str else memo_date
                    except ValueError:
                        i_date = memo_date
                    sid_str = (item_sale_ids[i] if i < len(item_sale_ids) else "").strip()
                    i_sale_id = int(sid_str) if sid_str.isdigit() else None
                    q_val = _to_float(qtys[i] if i < len(qtys) else 0, 0.0)
                    r_val = _to_float(rates[i] if i < len(rates) else 0, 0.0)
                    amt = round(q_val * r_val, 2)
                    grand += amt
                    db.session.add(CashMemoItem(
                        memo_id=memo.id,
                        item_date=i_date,
                        sale_id=i_sale_id,
                        particulars=p_txt,
                        quantity=q_val,
                        rate=r_val,
                        amount=amt,
                    ))
                    added += 1

                if added == 0:
                    raise ValueError("Add at least one item.")

                memo.grand_total = round(grand, 2)
                db.session.commit()
                flash(f"Cash Memo {memo.memo_no} saved.", "success")
                return redirect(url_for("cash_memo_view", memo_id=memo.id))
            except Exception as exc:
                db.session.rollback()
                flash(f"Error saving cash memo: {exc}", "danger")

        suggested_no = (memo.memo_no or "") if memo else ""
        return render_template(
            "cash_memo_form.html",
            memo=memo,
            suggested_no=suggested_no,
            today_str=today_ist.strftime("%Y-%m-%d"),
            clients=clients,
            products=products,
        )

    @app.route("/cash-memos/<int:memo_id>")
    def cash_memo_view(memo_id):
        memo = CashMemo.query.get_or_404(memo_id)
        return render_template("cash_memo_view.html", memo=memo, fmt_inr=format_indian_number)

    @app.route("/cash-memos/<int:memo_id>/delete", methods=["POST"])
    def cash_memo_delete(memo_id):
        memo = CashMemo.query.get_or_404(memo_id)
        no = memo.memo_no
        db.session.delete(memo)
        db.session.commit()
        flash(f"Cash Memo {no} deleted.", "success")
        return redirect(url_for("cash_memos_list"))

    @app.route("/cash-memos/<int:memo_id>/toggle-settled", methods=["POST"])
    def cash_memo_toggle_settled(memo_id):
        memo = CashMemo.query.get_or_404(memo_id)
        memo.is_settled = not bool(memo.is_settled)
        db.session.commit()
        status_lbl = "Settled (Closed)" if memo.is_settled else "Open (Running)"
        flash(f"Cash Memo {memo.memo_no or ('#' + str(memo.id))} marked as {status_lbl}.", "success")
        return redirect(request.referrer or url_for("cash_memos_list"))

    # -------------------------------------------------------------------------
    # Independent Challan Module (Admin-only, PDF + Print, no link to Sales)
    # -------------------------------------------------------------------------
    @app.route("/challans")
    def challans_list():
        month_filter = (request.args.get("month") or "").strip()
        q = (request.args.get("q") or "").strip()
        query = Challan.query
        if month_filter:
            try:
                yr, mo = map(int, month_filter.split("-"))
                m_start = date(yr, mo, 1)
                m_end = date(yr + 1, 1, 1) if mo == 12 else date(yr, mo + 1, 1)
                query = query.filter(Challan.challan_date >= m_start, Challan.challan_date < m_end)
            except Exception:
                pass
        if q:
            like = f"%{q}%"
            query = query.filter(db.or_(Challan.challan_no.ilike(like), Challan.customer_name.ilike(like)))
        challans = query.order_by(Challan.challan_date.desc(), Challan.id.desc()).all()
        total_amount = round(sum((c.grand_total or 0.0) for c in challans), 2)
        challans_page, pagination = paginate_items(challans)
        return render_template(
            "challans_list.html",
            challans=challans_page,
            pagination=pagination,
            month_filter=month_filter,
            q=q,
            total_amount=total_amount,
            fmt_inr=format_indian_number,
        )

    @app.route("/challans/new", methods=["GET", "POST"])
    @app.route("/challans/<int:challan_id>/edit", methods=["GET", "POST"])
    def challan_form(challan_id=None):
        challan = Challan.query.get_or_404(challan_id) if challan_id else None
        clients = Client.query.filter_by(is_active=True, is_client=True).order_by(Client.name.asc()).all()
        products = Product.query.order_by(Product.name.asc()).all()
        today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()

        if request.method == "POST":
            try:
                challan_no = (request.form.get("challan_no") or "").strip()
                challan_date = _parse_date(request.form.get("challan_date") or "")
                customer_name = (request.form.get("customer_name") or "").strip()
                vehicle_no = (request.form.get("vehicle_no") or "").strip()
                company_name = (request.form.get("company_name") or "MAYA CHEMICALS").strip() or "MAYA CHEMICALS"
                mobile = (request.form.get("mobile") or "+91 8506807392").strip()
                if not customer_name:
                    raise ValueError("Customer Name (M/s.) is required.")

                if challan_no:
                    dup = Challan.query.filter(Challan.challan_no == challan_no)
                    if challan:
                        dup = dup.filter(Challan.id != challan.id)
                    if dup.first():
                        raise ValueError(f"Challan No. '{challan_no}' already exists.")

                if not challan:
                    challan = Challan(challan_no=challan_no or None, challan_date=challan_date)
                    db.session.add(challan)
                else:
                    challan.challan_no = challan_no or None
                    challan.challan_date = challan_date

                challan.customer_name = customer_name
                challan.vehicle_no = vehicle_no
                challan.company_name = company_name
                challan.mobile = mobile

                db.session.flush()
                ChallanItem.query.filter_by(challan_id=challan.id).delete()

                parts = request.form.getlist("item_particulars[]")
                qtys = request.form.getlist("item_qty[]")
                amounts = request.form.getlist("item_amount[]")
                grand = 0.0
                added = 0
                for i in range(len(parts)):
                    p_txt = (parts[i] or "").strip()
                    if not p_txt:
                        continue
                    q_val = _to_float(qtys[i] if i < len(qtys) else 0, 0.0)
                    amt = round(_to_float(amounts[i] if i < len(amounts) else 0, 0.0), 2)
                    grand += amt
                    db.session.add(ChallanItem(
                        challan_id=challan.id,
                        particulars=p_txt,
                        quantity=q_val,
                        rate=0.0,
                        amount=amt,
                    ))
                    added += 1

                if added == 0:
                    raise ValueError("Add at least one item.")

                challan.grand_total = round(grand, 2)
                db.session.commit()
                flash(f"Challan {challan.challan_no or ('#' + str(challan.id))} saved.", "success")
                return redirect(url_for("challan_view", challan_id=challan.id))
            except Exception as exc:
                db.session.rollback()
                flash(f"Error saving challan: {exc}", "danger")

        suggested_no = (challan.challan_no or "") if challan else ""
        return render_template(
            "challan_form.html",
            challan=challan,
            suggested_no=suggested_no,
            today_str=today_ist.strftime("%Y-%m-%d"),
            clients=clients,
            products=products,
        )

    @app.route("/challans/<int:challan_id>")
    def challan_view(challan_id):
        challan = Challan.query.get_or_404(challan_id)
        return render_template("challan_view.html", challan=challan, fmt_inr=format_indian_number)

    @app.route("/challans/<int:challan_id>/delete", methods=["POST"])
    def challan_delete(challan_id):
        challan = Challan.query.get_or_404(challan_id)
        no = challan.challan_no or f"#{challan.id}"
        db.session.delete(challan)
        db.session.commit()
        flash(f"Challan {no} deleted.", "success")
        return redirect(url_for("challans_list"))

    # -------------------------------------------------------------------------
    # Bank Transactions Ledger (Credit & Debit from Android SMS / Manual)
    # -------------------------------------------------------------------------
    @app.route("/bank-transactions")
    def bank_transactions_list():
        month_filter = (request.args.get("month") or "").strip()
        type_filter = (request.args.get("type") or "").strip()
        q = (request.args.get("q") or "").strip()

        query = BankTransaction.query
        if month_filter:
            try:
                yr, mo = map(int, month_filter.split("-"))
                m_start = date(yr, mo, 1)
                m_end = date(yr + 1, 1, 1) if mo == 12 else date(yr, mo + 1, 1)
                query = query.filter(BankTransaction.txn_date >= m_start, BankTransaction.txn_date < m_end)
            except Exception:
                pass
        if type_filter in ("Credit", "Debit"):
            query = query.filter(BankTransaction.txn_type == type_filter)
        if q:
            like = f"%{q}%"
            query = query.filter(
                db.or_(
                    BankTransaction.party_info.ilike(like),
                    BankTransaction.reference_no.ilike(like),
                    BankTransaction.notes.ilike(like),
                    BankTransaction.raw_sms.ilike(like),
                )
            )

        txns = query.order_by(BankTransaction.txn_date.desc(), BankTransaction.id.desc()).all()
        total_credit = round(sum((t.amount or 0.0) for t in txns if t.txn_type == "Credit"), 2)
        total_debit = round(sum((t.amount or 0.0) for t in txns if t.txn_type == "Debit"), 2)
        net_flow = round(total_credit - total_debit, 2)
        current_bank_balance = _to_float(_get_app_setting("bank_balance", "0"), 0.0)

        txns_page, pagination = paginate_items(txns)
        today_str = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
        return render_template(
            "bank_transactions.html",
            txns=txns_page,
            pagination=pagination,
            month_filter=month_filter,
            type_filter=type_filter,
            q=q,
            total_credit=total_credit,
            total_debit=total_debit,
            net_flow=net_flow,
            current_bank_balance=current_bank_balance,
            today_str=today_str,
            fmt_inr=format_indian_number,
        )

    @app.route("/bank-transactions/add", methods=["POST"])
    def bank_transactions_add():
        try:
            txn_date = _parse_date(request.form.get("txn_date") or "")
            txn_type = "Credit" if (request.form.get("txn_type") or "") == "Credit" else "Debit"
            amount = _to_float(request.form.get("amount"), 0.0)
            if amount <= 0:
                raise ValueError("Amount must be greater than 0.")
            party_info = (request.form.get("party_info") or "").strip()[:255]
            reference_no = (request.form.get("reference_no") or "").strip()[:120]
            notes = (request.form.get("notes") or "").strip()[:500]
            cur_bal = _to_float(_get_app_setting("bank_balance", "0"), 0.0)
            new_bal = round(cur_bal + amount if txn_type == "Credit" else cur_bal - amount, 2)

            bt = BankTransaction(
                txn_date=txn_date,
                txn_type=txn_type,
                amount=round(amount, 2),
                bank_name="Union Bank of India",
                party_info=party_info or None,
                reference_no=reference_no or None,
                avl_balance=new_bal,
                notes=notes or None,
                source="manual",
            )
            db.session.add(bt)
            _set_app_setting("bank_balance", str(new_bal))
            db.session.commit()
            flash(f"Bank {txn_type} of ₹{amount:.2f} added. Bank balance updated to ₹{new_bal:.2f}.", "success")
        except Exception as exc:
            db.session.rollback()
            flash(f"Error: {exc}", "danger")
        return redirect(url_for("bank_transactions_list"))

    @app.route("/bank-transactions/<int:txn_id>/delete", methods=["POST"])
    def bank_transactions_delete(txn_id):
        bt = BankTransaction.query.get_or_404(txn_id)
        del_type = bt.txn_type
        del_amt = bt.amount or 0.0

        # Remove linked SmsIngestLog so the SMS can be re-ingested if needed
        SmsIngestLog.query.filter_by(target_table="bank_transaction", target_id=bt.id).delete()
        db.session.delete(bt)
        db.session.flush()

        # Re-update Bank Balance from latest remaining transaction, or reverse deleted amount
        latest = BankTransaction.query.filter(BankTransaction.avl_balance.isnot(None)).order_by(
            BankTransaction.txn_date.desc(), BankTransaction.id.desc()
        ).first()
        if latest and latest.avl_balance is not None:
            new_bal = round(latest.avl_balance, 2)
        else:
            cur_bal = _to_float(_get_app_setting("bank_balance", "0"), 0.0)
            new_bal = round(cur_bal - del_amt if del_type == "Credit" else cur_bal + del_amt, 2)
        _set_app_setting("bank_balance", str(new_bal))

        db.session.commit()
        flash(f"Bank transaction deleted. Bank balance updated to ₹{new_bal:.2f}.", "info")
        return redirect(url_for("bank_transactions_list"))

# -----------------------------------------------------------------------------
# Run (local dev)
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    app = create_app()
    app.run(host="0.0.0.0", port=5002, debug=True)



# -----------------------------------------------------------------------------
# Run (local dev)
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    app = create_app()
    app.run(host="0.0.0.0", port=5002, debug=True)
