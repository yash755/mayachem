# mcp_server.py — Read-Only MCP (Model Context Protocol) Streamable HTTP Endpoint
# Exposes read-only business intelligence & ledger tools for Claude Code and ChatGPT.
import hmac
import json
import os
from collections import OrderedDict, defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, jsonify, request
from sqlalchemy import func, text


SUPPORTED_PROTOCOL_VERSIONS = {"2025-06-18", "2025-03-26", "2024-11-05"}
DEFAULT_PROTOCOL_VERSION = "2025-03-26"
READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}


def _cors_headers():
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "POST, GET, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization, X-API-Key, Mcp-Session-Id, MCP-Protocol-Version",
        "Access-Control-Expose-Headers": "Mcp-Session-Id, MCP-Protocol-Version",
    }


def _json_response(payload, status=200):
    resp = Response(
        json.dumps(payload, default=str),
        status=status,
        mimetype="application/json",
    )
    for k, v in _cors_headers().items():
        resp.headers[k] = v
    return resp


def _rpc_result(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id, code, message, data=None):
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _check_auth():
    expected = (os.environ.get("MCP_API_KEY") or "").strip()
    if not expected:
        return False, 503, "MCP_API_KEY is not configured on the server."

    provided = ""
    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        provided = auth_header[7:].strip()
    elif request.headers.get("X-API-Key"):
        provided = (request.headers.get("X-API-Key") or "").strip()
    elif request.args.get("token"):
        provided = (request.args.get("token") or "").strip()

    if not provided or not hmac.compare_digest(provided, expected):
        return False, 401, "Unauthorized: invalid or missing MCP API token."

    return True, 200, None


def _safe_date(val):
    if not val:
        return None
    return datetime.strptime(val.strip(), "%Y-%m-%d").date()


def _ist_today():
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def _current_fy(d=None):
    d = d or _ist_today()
    y = d.year
    if d.month >= 4:
        return f"{str(y)[-2:]}-{str(y + 1)[-2:]}"
    return f"{str(y - 1)[-2:]}-{str(y)[-2:]}"


def _fy_dates(fy_str):
    start_y = 2000 + int(fy_str.split("-")[0])
    end_y = 2000 + int(fy_str.split("-")[1])
    return f"{start_y}-04-01", f"{end_y}-03-31"


def create_mcp_blueprint(ctx: dict) -> Blueprint:
    """
    Creates the read-only MCP Blueprint using the live SQLAlchemy models and helpers
    passed from app.py (avoids circular/double imports across Flask & Gunicorn).
    """
    bp = Blueprint("mcp", __name__)

    db = ctx["db"]
    AppSetting = ctx["AppSetting"]
    CashLedger = ctx["CashLedger"]
    ExpenseCategory = ctx["ExpenseCategory"]
    RecurringExpense = ctx["RecurringExpense"]
    Client = ctx["Client"]
    Sale = ctx["Sale"]
    SaleItem = ctx["SaleItem"]
    SalePayment = ctx["SalePayment"]
    ClientCollection = ctx["ClientCollection"]
    VendorCollection = ctx["VendorCollection"]
    Purchase = ctx["Purchase"]
    PurchaseItem = ctx["PurchaseItem"]
    PurchasePayment = ctx["PurchasePayment"]
    BottleType = ctx["BottleType"]
    Product = ctx["Product"]
    ProductBatch = ctx["ProductBatch"]
    ProductWastage = ctx["ProductWastage"]
    Employee = ctx["Employee"]
    Expense = ctx["Expense"]
    CreditCardExpense = ctx["CreditCardExpense"]
    Loan = ctx["Loan"]
    LoanRepayment = ctx["LoanRepayment"]
    Location = ctx["Location"]
    Lead = ctx["Lead"]
    get_vendor_dues_fn = ctx["get_vendor_dues"]
    get_sales_outstanding_fn = ctx["get_sales_outstanding"]
    sale_item_actual_kg = ctx["sale_item_actual_kg"]
    get_cc_cycle_start_day = ctx["get_cc_cycle_start_day"]
    compute_cc_billing_month = ctx["compute_cc_billing_month"]
    get_cc_cycle_range = ctx["get_cc_cycle_range"]

    def _find_product(product_id=None, product_name=None):
        if product_id is not None:
            p = Product.query.get(int(product_id))
            if p:
                return p
        if product_name:
            name_clean = product_name.strip()
            p = Product.query.filter(func.lower(Product.name) == name_clean.lower()).first()
            if p:
                return p
            p = Product.query.filter(Product.name.ilike(f"%{name_clean}%")).first()
            if p:
                return p
        raise ValueError("Product not found. Call list_products to see available products.")

    # ------------------------------------------------------------------
    # Tool Implementations (Strictly Read-Only)
    # ------------------------------------------------------------------

    def tool_get_dashboard_summary(args):
        fy = (args.get("fy") or "").strip() or _current_fy()
        fy_start, fy_end = _fy_dates(fy)
        today = _ist_today()
        current_ym = today.strftime("%Y-%m")

        fy_totals = db.session.execute(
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
            {"fy_start": fy_start, "fy_end": fy_end},
        ).mappings().first()

        total_qty = float(fy_totals["total_qty"] or 0)
        total_sp = round(float(fy_totals["total_sp"] or 0), 2)
        total_cp = round(float(fy_totals["total_cp"] or 0), 2)
        total_freight = round(float(fy_totals["total_freight"] or 0), 2)

        total_expense = round(
            float(
                db.session.query(func.sum(Expense.amount))
                .filter(Expense.date >= fy_start, Expense.date <= fy_end)
                .scalar()
                or 0
            ),
            2,
        )
        total_net_profit = round(total_sp - (total_cp + total_freight + total_expense), 2)

        # Current month metrics
        cur_sales = db.session.execute(
            text("""
            SELECT
                ROUND(SUM(qty_kg),2) qty_kg,
                ROUND(SUM(sp),2) sp,
                ROUND(SUM(cp),2) cp,
                ROUND(SUM(freight),2) freight
            FROM (
                SELECT
                    sale.id,
                    SUM(sale_item.quantity_kg) qty_kg,
                    SUM(sale_item.selling_rate_per_kg * sale_item.quantity_kg) sp,
                    SUM(sale_item.cost_rate_per_kg * sale_item.quantity_kg) cp,
                    COALESCE(sale.freight,0) freight
                FROM sale
                JOIN sale_item ON sale_item.sale_id = sale.id
                WHERE strftime('%Y-%m', sale.date) = :ym
                GROUP BY sale.id
            ) per_sale
            """),
            {"ym": current_ym},
        ).mappings().first()

        cm_sp = round(float(cur_sales["sp"] or 0), 2)
        cm_cp = round(float(cur_sales["cp"] or 0), 2)
        cm_freight = round(float(cur_sales["freight"] or 0), 2)
        cm_gross_pl = round(cm_sp - (cm_cp + cm_freight), 2)
        cm_given_exp = round(
            float(
                db.session.query(func.sum(Expense.amount))
                .filter(func.strftime("%Y-%m", Expense.date) == current_ym, Expense.is_given == True)
                .scalar()
                or 0
            ),
            2,
        )
        cm_not_given_exp = round(
            float(
                db.session.query(func.sum(Expense.amount))
                .filter(func.strftime("%Y-%m", Expense.date) == current_ym, Expense.is_given == False)
                .scalar()
                or 0
            ),
            2,
        )
        cm_net_pl = round(cm_gross_pl - (cm_given_exp + cm_not_given_exp), 2)

        # Working capital & liquidity
        total_receivable = round(sum(s.balance_due() for s in Sale.query.all()), 2)
        total_payable = round(sum(p.balance_due() for p in Purchase.query.all()), 2)
        stock_value = round(sum((p.current_stock_kg or 0) * (p.valuation_rate or 0) for p in Product.query.all()), 2)

        bank_setting = AppSetting.query.filter_by(key="bank_balance").first()
        bank_balance = round(float(bank_setting.value), 2) if bank_setting and bank_setting.value else 0.0

        cash_rec = float(
            db.session.query(func.sum(CashLedger.amount)).filter(CashLedger.transaction_type == "Received").scalar() or 0
        )
        cash_used = float(
            db.session.query(func.sum(CashLedger.amount)).filter(CashLedger.transaction_type == "Used").scalar() or 0
        )
        cash_in_hand = round(cash_rec - cash_used, 2)

        not_given_list = Expense.query.filter_by(is_given=False).all()
        not_yet_given_total = round(sum((e.amount or 0) for e in not_given_list), 2)

        net_working_capital = round(
            total_receivable + stock_value + bank_balance + cash_in_hand - total_payable - not_yet_given_total, 2
        )

        # Loans summary
        active_loans = Loan.query.filter_by(is_closed=False).all()
        loans_given_out = round(sum(l.outstanding() for l in active_loans if l.loan_type == "given"), 2)
        loans_taken_out = round(sum(l.outstanding() for l in active_loans if l.loan_type == "taken"), 2)

        return {
            "financial_year": fy,
            "fy_range": {"start": fy_start, "end": fy_end},
            "fy_summary": {
                "total_qty_kg": total_qty,
                "total_sales": total_sp,
                "total_cost": total_cp,
                "total_freight": total_freight,
                "total_expense": total_expense,
                "net_profit": total_net_profit,
            },
            "current_month": {
                "month": current_ym,
                "qty_kg": float(cur_sales["qty_kg"] or 0),
                "sales": cm_sp,
                "cost": cm_cp,
                "freight": cm_freight,
                "profit_before_expenses": cm_gross_pl,
                "expense_given": cm_given_exp,
                "expense_not_yet_given": cm_not_given_exp,
                "net_pl": cm_net_pl,
            },
            "working_capital": {
                "client_receivables": total_receivable,
                "stock_value": stock_value,
                "bank_balance": bank_balance,
                "cash_in_hand": cash_in_hand,
                "not_yet_given_expenses": not_yet_given_total,
                "not_yet_given_count": len(not_given_list),
                "vendor_payables": total_payable,
                "net_working_capital": net_working_capital,
            },
            "loans_summary": {
                "active_count": len(active_loans),
                "given_outstanding": loans_given_out,
                "taken_outstanding": loans_taken_out,
            },
        }

    def tool_get_monthly_performance(args):
        limit = int(args.get("limit") or 24)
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
            LIMIT :lim
            """),
            {"lim": limit},
        ).mappings().all()

        given_exp = dict(
            db.session.query(func.strftime("%Y-%m", Expense.date), func.sum(Expense.amount))
            .filter(Expense.is_given == True)
            .group_by(func.strftime("%Y-%m", Expense.date))
            .all()
        )
        not_given_exp = dict(
            db.session.query(func.strftime("%Y-%m", Expense.date), func.sum(Expense.amount))
            .filter(Expense.is_given == False)
            .group_by(func.strftime("%Y-%m", Expense.date))
            .all()
        )

        rows = []
        for m in monthly_raw:
            ym = m["ym"]
            qty = float(m["qty_kg"] or 0)
            sp = float(m["sp"] or 0)
            cp = float(m["cp"] or 0)
            freight = float(m["freight"] or 0)
            exp_given = round(float(given_exp.get(ym, 0) or 0), 2)
            exp_not_given = round(float(not_given_exp.get(ym, 0) or 0), 2)
            gross_pl = round(sp - (cp + freight), 2)
            net_pl = round(gross_pl - exp_given, 2)
            rows.append({
                "month": ym,
                "qty_kg": qty,
                "sales": sp,
                "cost": cp,
                "freight": freight,
                "profit_before_expenses": gross_pl,
                "expense_given": exp_given,
                "expense_not_yet_given": exp_not_given,
                "net_profit": net_pl,
            })

        totals = {
            "qty_kg": round(sum(r["qty_kg"] for r in rows), 2),
            "sales": round(sum(r["sales"] for r in rows), 2),
            "cost": round(sum(r["cost"] for r in rows), 2),
            "freight": round(sum(r["freight"] for r in rows), 2),
            "profit_before_expenses": round(sum(r["profit_before_expenses"] for r in rows), 2),
            "expense_given": round(sum(r["expense_given"] for r in rows), 2),
            "expense_not_yet_given": round(sum(r["expense_not_yet_given"] for r in rows), 2),
            "net_profit": round(sum(r["net_profit"] for r in rows), 2),
        }
        return {"months": rows, "totals": totals}

    def tool_list_sales(args):
        client_name = (args.get("client_name") or "").strip()
        month = (args.get("month") or "").strip()
        start_date = _safe_date(args.get("start_date"))
        end_date = _safe_date(args.get("end_date"))
        sale_type = (args.get("sale_type") or "").strip().lower()
        payment_status = (args.get("payment_status") or "").strip().lower()
        limit = min(int(args.get("limit") or 50), 200)

        query = Sale.query
        if client_name:
            query = query.filter(Sale.client_name.ilike(f"%{client_name}%"))
        if month:
            query = query.filter(func.strftime("%Y-%m", Sale.date) == month)
        if start_date:
            query = query.filter(Sale.date >= start_date)
        if end_date:
            query = query.filter(Sale.date <= end_date)
        if sale_type:
            query = query.filter(func.lower(Sale.sale_type) == sale_type)

        sales = query.order_by(Sale.date.desc(), Sale.id.desc()).all()
        if payment_status:
            sales = [s for s in sales if s.payment_status().lower() == payment_status]

        total_count = len(sales)
        summary_sp = round(sum(s.total_sp() for s in sales), 2)
        summary_total = round(sum(s.total_amount() for s in sales), 2)
        summary_pl = round(sum(s.pl() for s in sales), 2)
        summary_bal = round(sum(s.balance_due() for s in sales), 2)

        result_rows = []
        for s in sales[:limit]:
            items_out = []
            for it in s.items:
                items_out.append({
                    "product": it.product.name if it.product else (it.bottle_type.label if it.bottle_type else "Unlinked"),
                    "quantity_kg": round(it.quantity_kg or 0, 2),
                    "cost_rate": it.cost_rate_per_kg or 0,
                    "selling_rate": it.selling_rate_per_kg or 0,
                    "gst_percent": it.gst_percent or 0,
                })
            result_rows.append({
                "id": s.id,
                "date": s.date.isoformat() if s.date else None,
                "client_name": s.client_name,
                "sale_type": s.sale_type,
                "qty_kg": round(s.total_qty, 2),
                "subtotal_sp": s.total_sp(),
                "total_cp": s.total_cp(),
                "freight": s.freight or 0,
                "misc_amount": s.misc_amount or 0,
                "grand_total": s.total_amount(),
                "pl": s.pl(),
                "received": s.total_received(),
                "balance_due": s.balance_due(),
                "payment_status": s.payment_status(),
                "items": items_out,
            })

        return {
            "total_matching": total_count,
            "returned": len(result_rows),
            "summary": {
                "total_sp": summary_sp,
                "grand_total": summary_total,
                "total_pl": summary_pl,
                "total_balance_due": summary_bal,
            },
            "sales": result_rows,
        }

    def tool_get_sales_outstanding(args):
        report = get_sales_outstanding_fn()
        rows = [
            {"client_name": name, **vals}
            for name, vals in sorted(report.items(), key=lambda x: x[1]["balance"], reverse=True)
        ]
        total_balance = round(sum(r["balance"] for r in rows), 2)
        return {"total_receivable": total_balance, "client_count": len(rows), "clients": rows}

    def tool_get_payment_aging(args):
        sales = Sale.query.all()
        today = _ist_today()
        buckets = {
            "0-15 Days": {"amount": 0.0, "count": 0},
            "16-30 Days": {"amount": 0.0, "count": 0},
            "31+ Days": {"amount": 0.0, "count": 0},
        }
        details = []
        for s in sales:
            bal = s.balance_due()
            if bal > 0:
                age = (today - s.date).days
                bucket = "0-15 Days" if age <= 15 else ("16-30 Days" if age <= 30 else "31+ Days")
                buckets[bucket]["amount"] = round(buckets[bucket]["amount"] + bal, 2)
                buckets[bucket]["count"] += 1
                details.append({
                    "sale_id": s.id,
                    "date": s.date.isoformat(),
                    "client_name": s.client_name,
                    "balance": bal,
                    "age_days": age,
                    "bucket": bucket,
                })
        details.sort(key=lambda x: x["age_days"], reverse=True)
        total_out = round(sum(b["amount"] for b in buckets.values()), 2)
        for b in buckets:
            buckets[b]["pct"] = round((buckets[b]["amount"] / total_out * 100), 2) if total_out > 0 else 0.0
        return {"total_outstanding": total_out, "buckets": buckets, "invoices": details}

    def tool_get_party_profitability(args):
        sales = Sale.query.all()
        report = {}
        for s in sales:
            c = s.client_name
            if c not in report:
                report[c] = {"revenue": 0.0, "cost": 0.0, "profit": 0.0, "qty_kg": 0.0}
            rev = s.total_sp()
            cost = s.total_cp() + (s.freight or 0) + (s.misc_amount or 0)
            report[c]["revenue"] += rev
            report[c]["cost"] += cost
            report[c]["profit"] += rev - cost
            report[c]["qty_kg"] += s.total_qty

        rows = []
        for c, d in report.items():
            margin = (d["profit"] / d["revenue"] * 100) if d["revenue"] != 0 else 0.0
            rows.append({
                "client_name": c,
                "revenue": round(d["revenue"], 2),
                "cost": round(d["cost"], 2),
                "profit": round(d["profit"], 2),
                "margin_pct": round(margin, 2),
                "qty_kg": round(d["qty_kg"], 2),
            })
        rows.sort(key=lambda x: x["profit"], reverse=True)
        return {"client_count": len(rows), "clients": rows}

    def tool_get_party_reorder_trends(args):
        status_filter = (args.get("status") or "").strip().lower()
        clients = Client.query.filter_by(is_active=True, is_client=True).all()
        today = _ist_today()
        trends = []
        for client in clients:
            sales = Sale.query.filter_by(client_name=client.name).order_by(Sale.date.asc()).all()
            if len(sales) < 2:
                continue
            intervals = [
                (sales[i].date - sales[i - 1].date).days
                for i in range(1, len(sales))
                if (sales[i].date - sales[i - 1].date).days >= 0
            ]
            if not intervals:
                continue
            avg_days = sum(intervals) / len(intervals)
            last_date = sales[-1].date
            expected_date = last_date + timedelta(days=avg_days)
            days_until = (expected_date - today).days
            status = "Overdue" if days_until < 0 else ("Due Soon" if days_until <= 7 else "Normal")
            if status_filter and status.lower() != status_filter:
                continue
            trends.append({
                "client_name": client.name,
                "total_orders": len(sales),
                "avg_cycle_days": round(avg_days, 1),
                "last_order_date": last_date.isoformat(),
                "expected_next_date": expected_date.isoformat(),
                "days_until_expected": days_until,
                "status": status,
            })
        trends.sort(key=lambda x: x["last_order_date"], reverse=True)
        return {"count": len(trends), "trends": trends}

    def tool_get_black_bill_report(args):
        black_sales = Sale.query.filter_by(sale_type="black_bill").order_by(Sale.date.desc(), Sale.id.desc()).all()
        product_map = {p.id: p for p in Product.query.all()}
        aggr = defaultdict(lambda: {"product_name": "", "total_qty_kg": 0.0, "total_amount": 0.0, "sale_count": 0, "current_stock_kg": None})
        overall_qty = 0.0
        overall_amt = 0.0

        for sale in black_sales:
            for item in sale.items:
                qty = item.quantity_kg or 0.0
                amt = qty * (item.selling_rate_per_kg or 0.0)
                if item.product_id and item.product_id in product_map:
                    p = product_map[item.product_id]
                    key = f"prod_{p.id}"
                    aggr[key]["product_name"] = p.name
                    aggr[key]["current_stock_kg"] = p.current_stock_kg
                elif item.bottle_type_id:
                    bt = BottleType.query.get(item.bottle_type_id)
                    key = f"bt_{item.bottle_type_id}"
                    aggr[key]["product_name"] = bt.label if bt else f"Bottle #{item.bottle_type_id}"
                else:
                    key = "unlinked"
                    aggr[key]["product_name"] = "Other / Unlinked"
                aggr[key]["total_qty_kg"] = round(aggr[key]["total_qty_kg"] + qty, 2)
                aggr[key]["total_amount"] = round(aggr[key]["total_amount"] + amt, 2)
                aggr[key]["sale_count"] += 1
                overall_qty += qty
                overall_amt += amt

        summaries = sorted(aggr.values(), key=lambda x: x["total_qty_kg"], reverse=True)
        return {
            "overall_total_qty_kg": round(overall_qty, 2),
            "overall_total_amount": round(overall_amt, 2),
            "sale_count": len(black_sales),
            "by_product": summaries,
        }

    def tool_get_monthly_product_pivot(args):
        ym = (args.get("month") or "").strip() or _ist_today().strftime("%Y-%m")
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
            {"ym": ym},
        ).mappings().all()

        pivot = defaultdict(dict)
        col_totals = defaultdict(float)
        for r in rows:
            qty = round(float(r["qty_kg"] or 0), 2)
            pivot[r["client_name"]][r["product_name"]] = qty
            col_totals[r["product_name"]] = round(col_totals[r["product_name"]] + qty, 2)

        client_rows = [
            {"client_name": c, "products": prods, "total_kg": round(sum(prods.values()), 2)}
            for c, prods in sorted(pivot.items())
        ]
        return {
            "month": ym,
            "grand_total_kg": round(sum(col_totals.values()), 2),
            "product_totals_kg": dict(col_totals),
            "clients": client_rows,
        }

    def tool_list_parties(args):
        role = (args.get("role") or "all").strip().lower()
        q = (args.get("q") or "").strip()
        active_only = args.get("active_only", True)

        query = Client.query
        if active_only:
            query = query.filter_by(is_active=True)
        if role == "client":
            query = query.filter_by(is_client=True)
        elif role == "vendor":
            query = query.filter_by(is_vendor=True)
        elif role == "other":
            query = query.filter_by(is_other=True)
        if q:
            query = query.filter(Client.name.ilike(f"%{q}%"))

        parties = query.order_by(Client.name.asc()).all()
        return {
            "count": len(parties),
            "parties": [
                {
                    "id": c.id,
                    "name": c.name,
                    "phone": c.phone,
                    "gst": c.gst,
                    "address": c.address,
                    "opening_balance": c.opening_balance,
                    "is_client": c.is_client,
                    "is_vendor": c.is_vendor,
                    "is_other": c.is_other,
                    "is_active": c.is_active,
                }
                for c in parties
            ],
        }

    def tool_get_party_ledger(args):
        name_q = (args.get("name") or "").strip()
        if not name_q:
            raise ValueError("'name' is required.")
        party_type = (args.get("party_type") or "client").strip().lower()
        month_filter = (args.get("month") or "").strip()

        # Resolve exact name (case-insensitive / partial fallback)
        client_obj = Client.query.filter(func.lower(Client.name) == name_q.lower()).first()
        if not client_obj:
            client_obj = Client.query.filter(Client.name.ilike(f"%{name_q}%")).first()
        resolved_name = client_obj.name if client_obj else name_q

        transactions = []
        opening_bal = client_obj.opening_balance if client_obj else 0.0
        if opening_bal != 0 and party_type in ("client", "combined"):
            transactions.append({
                "date": None,
                "desc": "Opening Balance",
                "debit": opening_bal if opening_bal > 0 else 0.0,
                "credit": abs(opening_bal) if opening_bal < 0 else 0.0,
                "side": "client",
                "id_for_sort": -999999,
            })

        if party_type in ("client", "combined"):
            for s in Sale.query.filter_by(client_name=resolved_name).all():
                amt = s.total_amount()
                transactions.append({
                    "date": s.date,
                    "desc": f"Sale Invoice #{s.id}",
                    "debit": amt,
                    "credit": 0.0,
                    "side": "sale",
                    "payment_status": s.payment_status(),
                    "id_for_sort": s.id,
                })
                for p in s.payments:
                    if p.collection_id:
                        continue
                    transactions.append({
                        "date": p.date,
                        "desc": f"Payment Recd (Sale #{s.id})",
                        "debit": 0.0,
                        "credit": p.amount,
                        "side": "receipt",
                        "id_for_sort": p.id,
                    })
            if client_obj:
                for c in client_obj.collections:
                    inv_ids = [str(p.sale_id) for p in c.payments]
                    desc = f"Bulk Payment ({c.mode or 'N/A'})" + (f" - Inv: {', '.join(inv_ids)}" if inv_ids else "")
                    transactions.append({
                        "date": c.date,
                        "desc": desc,
                        "debit": 0.0,
                        "credit": c.amount,
                        "side": "receipt",
                        "id_for_sort": -c.id,
                    })

        if party_type in ("vendor", "combined"):
            for pur in Purchase.query.filter_by(vendor_name=resolved_name).all():
                cost = pur.total_cost()
                transactions.append({
                    "date": pur.date,
                    "desc": f"Purchase Invoice #{pur.id}",
                    "debit": 0.0,
                    "credit": cost,
                    "side": "purchase",
                    "payment_status": pur.payment_status(),
                    "id_for_sort": pur.id,
                })
                for pay in pur.payments:
                    if pay.collection_id:
                        continue
                    transactions.append({
                        "date": pay.date,
                        "desc": f"Payment Made (Purchase #{pur.id})",
                        "debit": pay.amount,
                        "credit": 0.0,
                        "side": "payment",
                        "id_for_sort": pay.id,
                    })
            for vc in VendorCollection.query.filter_by(vendor_name=resolved_name).all():
                inv_ids = [str(p.purchase_id) for p in vc.payments]
                desc = f"Bulk Payment ({vc.mode or 'N/A'})" + (f" - Inv: {', '.join(inv_ids)}" if inv_ids else "")
                transactions.append({
                    "date": vc.date,
                    "desc": desc,
                    "debit": vc.amount,
                    "credit": 0.0,
                    "side": "payment",
                    "id_for_sort": -vc.id,
                })

        transactions.sort(key=lambda t: (t["date"] or date(1900, 1, 1), t.get("id_for_sort", 0)))

        if month_filter:
            yr, mo = map(int, month_filter.split("-"))
            filter_start = date(yr, mo, 1)
            pre = [t for t in transactions if t["date"] is None or t["date"] < filter_start]
            sel = [t for t in transactions if t["date"] and t["date"].year == yr and t["date"].month == mo]
            pre_d = sum(t["debit"] for t in pre)
            pre_c = sum(t["credit"] for t in pre)
            net_open = (pre_c - pre_d) if party_type == "vendor" else (pre_d - pre_c)
            open_row = {
                "date": None,
                "desc": f"Opening / Carry Forward (as of {filter_start.isoformat()})",
                "debit": max(0.0, -net_open) if party_type == "vendor" else max(0.0, net_open),
                "credit": max(0.0, net_open) if party_type == "vendor" else max(0.0, -net_open),
                "side": "vendor" if party_type == "vendor" else "client",
            }
            transactions = [open_row] + sel

        running = 0.0
        out_txs = []
        for t in transactions:
            if party_type == "vendor":
                running = round(running + t["credit"] - t["debit"], 2)
            elif party_type == "client":
                running = round(running + t["debit"] - t["credit"], 2)
            else:
                if t.get("side") in ("sale", "receipt", "client"):
                    running = round(running + t["debit"] - t["credit"], 2)
                else:
                    running = round(running - (t["credit"] - t["debit"]), 2)
            out_txs.append({
                "date": t["date"].isoformat() if t["date"] else "Opening",
                "desc": t["desc"],
                "debit": round(t["debit"], 2),
                "credit": round(t["credit"], 2),
                "balance": running,
                "payment_status": t.get("payment_status"),
            })

        return {
            "party_name": resolved_name,
            "party_type": party_type,
            "month_filter": month_filter or "all",
            "closing_balance": running,
            "transaction_count": len(out_txs),
            "transactions": out_txs,
        }

    def tool_list_purchases(args):
        vendor_name = (args.get("vendor_name") or "").strip()
        month = (args.get("month") or "").strip()
        start_date = _safe_date(args.get("start_date"))
        end_date = _safe_date(args.get("end_date"))
        payment_status = (args.get("payment_status") or "").strip().lower()
        limit = min(int(args.get("limit") or 50), 200)

        query = Purchase.query
        if vendor_name:
            query = query.filter(Purchase.vendor_name.ilike(f"%{vendor_name}%"))
        if month:
            query = query.filter(func.strftime("%Y-%m", Purchase.date) == month)
        if start_date:
            query = query.filter(Purchase.date >= start_date)
        if end_date:
            query = query.filter(Purchase.date <= end_date)

        purchases = query.order_by(Purchase.date.desc(), Purchase.id.desc()).all()
        if payment_status:
            purchases = [p for p in purchases if p.payment_status().lower() == payment_status]

        prod_map = {p.id: p.name for p in Product.query.all()}
        rows = []
        for p in purchases[:limit]:
            rows.append({
                "id": p.id,
                "date": p.date.isoformat() if p.date else None,
                "vendor_name": p.vendor_name,
                "total_qty_kg": p.total_quantity(),
                "freight": p.freight or 0,
                "total_cost": p.total_cost(),
                "total_paid": p.total_paid(),
                "balance_due": p.balance_due(),
                "payment_status": p.payment_status(),
                "items": [
                    {
                        "product": prod_map.get(it.product_id, "Unlinked"),
                        "quantity_kg": it.quantity_kg,
                        "rate_per_kg": it.rate_per_kg,
                    }
                    for it in p.items
                ],
            })

        return {
            "total_matching": len(purchases),
            "returned": len(rows),
            "summary": {
                "total_cost": round(sum(p.total_cost() for p in purchases), 2),
                "total_paid": round(sum(p.total_paid() for p in purchases), 2),
                "total_balance_due": round(sum(p.balance_due() for p in purchases), 2),
            },
            "purchases": rows,
        }

    def tool_get_vendor_dues(args):
        report = get_vendor_dues_fn()
        rows = [
            {"vendor_name": name, **{k: round(v, 2) for k, v in vals.items()}}
            for name, vals in sorted(report.items(), key=lambda x: x[1]["balance"], reverse=True)
            if vals["balance"] != 0
        ]
        return {
            "total_payable": round(sum(r["balance"] for r in rows), 2),
            "vendor_count": len(rows),
            "vendors": rows,
        }

    def tool_get_payments_flow(args):
        month_filter = (args.get("month") or "").strip()
        party_q = (args.get("party_name") or "").strip().lower()

        received = []
        sent = []

        for sp, sale in db.session.query(SalePayment, Sale).join(Sale, SalePayment.sale_id == Sale.id).filter(SalePayment.collection_id.is_(None)).all():
            if month_filter and sp.date.strftime("%Y-%m") != month_filter:
                continue
            if party_q and party_q not in (sale.client_name or "").lower():
                continue
            received.append({
                "date": sp.date.isoformat(),
                "party": sale.client_name,
                "amount": round(sp.amount or 0, 2),
                "mode": sp.mode or "—",
                "notes": sp.notes or "",
                "ref": f"Sale #{sale.id}",
            })

        for cc, client in db.session.query(ClientCollection, Client).join(Client, ClientCollection.client_id == Client.id).all():
            if month_filter and cc.date.strftime("%Y-%m") != month_filter:
                continue
            if party_q and party_q not in (client.name or "").lower():
                continue
            received.append({
                "date": cc.date.isoformat(),
                "party": client.name,
                "amount": round(cc.amount or 0, 2),
                "mode": cc.mode or "—",
                "notes": cc.notes or "",
                "ref": f"Bulk Collection #{cc.id}",
            })

        for pp, pur in db.session.query(PurchasePayment, Purchase).join(Purchase, PurchasePayment.purchase_id == Purchase.id).filter(PurchasePayment.collection_id.is_(None)).all():
            if month_filter and pp.date.strftime("%Y-%m") != month_filter:
                continue
            if party_q and party_q not in (pur.vendor_name or "").lower():
                continue
            sent.append({
                "date": pp.date.isoformat(),
                "party": pur.vendor_name,
                "amount": round(pp.amount or 0, 2),
                "mode": pp.mode or "—",
                "notes": pp.notes or "",
                "ref": f"Purchase #{pur.id}",
            })

        for vc in VendorCollection.query.all():
            if month_filter and vc.date.strftime("%Y-%m") != month_filter:
                continue
            if party_q and party_q not in (vc.vendor_name or "").lower():
                continue
            sent.append({
                "date": vc.date.isoformat(),
                "party": vc.vendor_name,
                "amount": round(vc.amount or 0, 2),
                "mode": vc.mode or "—",
                "notes": vc.notes or "",
                "ref": f"Bulk Payment #{vc.id}",
            })

        received.sort(key=lambda x: x["date"], reverse=True)
        sent.sort(key=lambda x: x["date"], reverse=True)
        tot_rec = round(sum(r["amount"] for r in received), 2)
        tot_sent = round(sum(s["amount"] for s in sent), 2)

        return {
            "month": month_filter or "all",
            "total_received": tot_rec,
            "total_sent": tot_sent,
            "net_flow": round(tot_rec - tot_sent, 2),
            "received": received,
            "sent": sent,
        }

    def tool_list_products(args):
        low_stock_only = bool(args.get("low_stock_only", False))
        products = Product.query.order_by(Product.name.asc()).all()
        rows = []
        total_val = 0.0
        for p in products:
            is_low = (p.current_stock_kg or 0) <= (p.min_stock_kg or 0)
            if low_stock_only and not is_low:
                continue
            batches = [
                {"rate": b.rate, "quantity_kg": b.quantity_kg, "value": round(b.quantity_kg * b.rate, 2)}
                for b in p.batches
                if b.quantity_kg != 0
            ]
            est_val = round(sum(b["value"] for b in batches), 2) if batches else round((p.current_stock_kg or 0) * (p.valuation_rate or 0), 2)
            total_val = round(total_val + est_val, 2)
            rows.append({
                "id": p.id,
                "name": p.name,
                "current_stock_kg": p.current_stock_kg,
                "min_stock_kg": p.min_stock_kg,
                "is_low_stock": is_low,
                "valuation_rate": p.valuation_rate,
                "estimated_value": est_val,
                "batches": batches,
            })
        return {"product_count": len(rows), "total_stock_value": total_val, "products": rows}

    def tool_get_product_ledger(args):
        p = _find_product(args.get("product_id"), args.get("product_name"))
        month_filter = (args.get("month") or "").strip()

        purchases_q = db.session.query(PurchaseItem, Purchase).join(Purchase).filter(PurchaseItem.product_id == p.id).all()
        sales_q = db.session.query(SaleItem, Sale).join(Sale).filter(SaleItem.product_id == p.id).all()
        wastages_q = ProductWastage.query.filter_by(product_id=p.id).all()

        lifetime_added = sum(i.quantity_kg or 0 for i, _ in purchases_q)
        lifetime_reduced = sum(i.quantity_kg or 0 for i, _ in sales_q) + sum(w.quantity_kg or 0 for w in wastages_q)
        starting = round((p.current_stock_kg or 0) - lifetime_added + lifetime_reduced, 2)

        entries = []
        for item, pur in purchases_q:
            entries.append({"date": pur.date, "type": "Purchase", "party": pur.vendor_name, "qty_change": item.quantity_kg or 0, "rate": item.rate_per_kg or 0, "ref": f"Purchase #{pur.id}"})
        for item, sale in sales_q:
            entries.append({"date": sale.date, "type": "Sale", "party": sale.client_name, "qty_change": -(item.quantity_kg or 0), "rate": item.selling_rate_per_kg or 0, "ref": f"Sale #{sale.id}"})
        for w in wastages_q:
            entries.append({"date": w.date, "type": "Wastage", "party": w.notes or "Stock Wastage", "qty_change": -(w.quantity_kg or 0), "rate": w.rate_per_kg or 0, "ref": f"Wastage #{w.id}"})

        entries.sort(key=lambda x: (x["date"], 0 if x["type"] == "Purchase" else 1))
        running = starting
        filtered = []
        for e in entries:
            running = round(running + e["qty_change"], 2)
            if month_filter and e["date"].strftime("%Y-%m") != month_filter:
                continue
            filtered.append({
                "date": e["date"].isoformat(),
                "type": e["type"],
                "party": e["party"],
                "qty_change_kg": round(e["qty_change"], 2),
                "rate": e["rate"],
                "running_balance_kg": running,
                "ref": e["ref"],
            })

        filtered.reverse()
        return {
            "product_id": p.id,
            "product_name": p.name,
            "current_stock_kg": p.current_stock_kg,
            "month_filter": month_filter or "all",
            "total_wasted_kg": round(sum(-e["qty_change_kg"] for e in filtered if e["type"] == "Wastage"), 2),
            "batches": [{"rate": b.rate, "quantity_kg": b.quantity_kg} for b in p.batches if b.quantity_kg != 0],
            "entries": filtered,
        }

    def tool_list_expenses(args):
        q = (args.get("q") or "").strip()
        category = (args.get("category") or "").strip()
        month = (args.get("month") or "").strip()
        start_date = _safe_date(args.get("start_date"))
        end_date = _safe_date(args.get("end_date"))
        is_given = args.get("is_given")
        limit = min(int(args.get("limit") or 100), 300)

        query = Expense.query
        if q:
            query = query.filter(db.or_(Expense.category.ilike(f"%{q}%"), Expense.description.ilike(f"%{q}%")))
        if category:
            query = query.filter(func.lower(Expense.category) == category.lower())
        if month:
            query = query.filter(func.strftime("%Y-%m", Expense.date) == month)
        if start_date:
            query = query.filter(Expense.date >= start_date)
        if end_date:
            query = query.filter(Expense.date <= end_date)
        if is_given is True:
            query = query.filter(Expense.is_given == True)
        elif is_given is False:
            query = query.filter(Expense.is_given == False)

        exps = query.order_by(Expense.date.desc(), Expense.id.desc()).all()
        given_total = round(sum((e.amount or 0) for e in exps if e.is_given), 2)
        not_given_total = round(sum((e.amount or 0) for e in exps if not e.is_given), 2)

        return {
            "total_matching": len(exps),
            "returned": min(len(exps), limit),
            "total_amount": round(given_total + not_given_total, 2),
            "given_total": given_total,
            "not_yet_given_total": not_given_total,
            "expenses": [
                {
                    "id": e.id,
                    "date": e.date.isoformat() if e.date else None,
                    "category": e.category,
                    "description": e.description,
                    "amount": round(e.amount or 0, 2),
                    "mode": e.mode,
                    "is_given": e.is_given,
                    "employee": e.employee.name if e.employee else None,
                }
                for e in exps[:limit]
            ],
        }

    def tool_get_expense_analysis(args):
        month = (args.get("month") or "").strip() or _ist_today().strftime("%Y-%m")
        exps = Expense.query.filter(func.strftime("%Y-%m", Expense.date) == month).all()

        report = {}
        total_amt = given_tot = not_given_tot = 0.0
        for e in exps:
            amt = e.amount or 0.0
            cat = e.category
            if cat not in report:
                report[cat] = {"total": 0.0, "given": 0.0, "not_yet_given": 0.0, "count": 0}
            report[cat]["total"] = round(report[cat]["total"] + amt, 2)
            report[cat]["count"] += 1
            total_amt += amt
            if e.is_given:
                report[cat]["given"] = round(report[cat]["given"] + amt, 2)
                given_tot += amt
            else:
                report[cat]["not_yet_given"] = round(report[cat]["not_yet_given"] + amt, 2)
                not_given_tot += amt

        cats = []
        for cat, d in sorted(report.items(), key=lambda x: x[1]["total"], reverse=True):
            pct = round((d["total"] / total_amt * 100), 2) if total_amt > 0 else 0.0
            cats.append({"category": cat, **d, "share_pct": pct})

        return {
            "month": month,
            "grand_total": round(total_amt, 2),
            "given_total": round(given_tot, 2),
            "not_yet_given_total": round(not_given_tot, 2),
            "transaction_count": len(exps),
            "by_category": cats,
        }

    def tool_get_cash_ledger(args):
        month_filter = (args.get("month") or "").strip()
        type_filter = (args.get("transaction_type") or "").strip()
        limit_days = min(int(args.get("limit_days") or 30), 120)

        all_items = CashLedger.query.all()
        all_items.sort(key=lambda x: (x.date or date.min, 0 if x.transaction_type == "Received" else 1, x.id))

        bal = 0.0
        item_balances = {}
        for it in all_items:
            bal = round(bal + ((it.amount or 0) if it.transaction_type == "Received" else -(it.amount or 0)), 2)
            item_balances[it.id] = bal

        grouped = OrderedDict()
        for it in all_items:
            grouped.setdefault(it.date, []).append(it)

        days = []
        for d, day_items in grouped.items():
            if month_filter and (not d or d.strftime("%Y-%m") != month_filter):
                continue
            day_rec = round(sum((x.amount or 0) for x in day_items if x.transaction_type == "Received"), 2)
            day_used = round(sum((x.amount or 0) for x in day_items if x.transaction_type == "Used"), 2)
            close_bal = item_balances[day_items[-1].id]
            open_bal = round(close_bal - day_rec + day_used, 2)
            vis = [x for x in day_items if not type_filter or x.transaction_type.lower() == type_filter.lower()]
            if not vis:
                continue
            days.append({
                "date": d.isoformat() if d else None,
                "opening_balance": open_bal,
                "received": day_rec,
                "used": day_used,
                "closing_balance": close_bal,
                "entries": [
                    {
                        "id": x.id,
                        "type": x.transaction_type,
                        "entity_or_category": x.client_name if x.transaction_type == "Received" else x.category,
                        "employee": x.employee.name if x.employee else None,
                        "notes": x.notes,
                        "amount": round(x.amount or 0, 2),
                        "balance_after": item_balances[x.id],
                        "copied_to_expenses": bool(x.expense_id),
                    }
                    for x in vis
                ],
            })

        days.reverse()
        return {
            "current_cash_in_hand": bal,
            "month_filter": month_filter or "all",
            "days_returned": min(len(days), limit_days),
            "days": days[:limit_days],
        }

    def tool_list_credit_card_expenses(args):
        billing_month = (args.get("billing_month") or "").strip()
        card = (args.get("card") or "").strip()
        status = (args.get("status") or "").strip().lower()
        copied = args.get("copied")

        cc_start_day = get_cc_cycle_start_day()
        current_bm = compute_cc_billing_month(_ist_today(), cc_start_day)
        c_start, c_end = get_cc_cycle_range(billing_month or current_bm, cc_start_day)

        query = CreditCardExpense.query
        if billing_month:
            query = query.filter(CreditCardExpense.billing_month == billing_month)
        if card:
            query = query.filter(CreditCardExpense.card_bank.ilike(f"%{card}%"))
        if status:
            query = query.filter(func.lower(CreditCardExpense.status) == status)
        if copied is True:
            query = query.filter(CreditCardExpense.expense_id.isnot(None))
        elif copied is False:
            query = query.filter(CreditCardExpense.expense_id.is_(None))

        rows = query.order_by(CreditCardExpense.txn_date.desc(), CreditCardExpense.id.desc()).all()
        return {
            "billing_cycle_start_day": cc_start_day,
            "current_billing_month": current_bm,
            "cycle_window": {"start": c_start.isoformat(), "end": c_end.isoformat()},
            "count": len(rows),
            "total_amount": round(sum((r.amount or 0) for r in rows), 2),
            "uncopied_total": round(sum((r.amount or 0) for r in rows if not r.expense_id), 2),
            "transactions": [
                {
                    "id": r.id,
                    "txn_date": r.txn_date.isoformat() if r.txn_date else None,
                    "billing_month": r.billing_month,
                    "card": f"{r.card_bank} xx{r.card_last4}",
                    "merchant": r.merchant,
                    "category": r.category,
                    "amount": round(r.amount or 0, 2),
                    "status": r.status,
                    "copied_to_expense_id": r.expense_id,
                }
                for r in rows
            ],
        }

    def tool_list_employees_and_salaries(args):
        month = (args.get("month") or "").strip() or _ist_today().strftime("%Y-%m")
        employees = Employee.query.order_by(Employee.name.asc()).all()
        rows = []
        for emp in employees:
            paid = round(
                sum(
                    (e.amount or 0)
                    for e in Expense.query.filter_by(employee_id=emp.id).all()
                    if e.date and e.date.strftime("%Y-%m") == month
                ),
                2,
            )
            rows.append({
                "id": emp.id,
                "name": emp.name,
                "monthly_salary": emp.monthly_salary,
                "paid_in_month": paid,
                "salary_left": round(max(0.0, (emp.monthly_salary or 0) - paid), 2),
            })

        recurring = [
            {"name": r.name, "monthly_amount": r.amount}
            for r in RecurringExpense.query.order_by(RecurringExpense.name.asc()).all()
        ]
        return {
            "month": month,
            "total_salary_budget": round(sum(r["monthly_salary"] for r in rows), 2),
            "total_salary_paid": round(sum(r["paid_in_month"] for r in rows), 2),
            "total_salary_left": round(sum(r["salary_left"] for r in rows), 2),
            "employees": rows,
            "recurring_fixed_expenses": recurring,
        }

    def tool_list_loans(args):
        loan_type = (args.get("loan_type") or "all").strip().lower()
        status = (args.get("status") or "active").strip().lower()

        query = Loan.query
        if loan_type in ("given", "taken"):
            query = query.filter_by(loan_type=loan_type)
        loans = query.order_by(Loan.date_issued.desc()).all()
        if status == "active":
            loans = [l for l in loans if not l.is_closed]
        elif status == "closed":
            loans = [l for l in loans if l.is_closed]

        rows = []
        for l in loans:
            rows.append({
                "id": l.id,
                "loan_name": l.loan_name,
                "party_name": l.party_name,
                "loan_type": l.loan_type,
                "status": l.status(),
                "principal": l.principal,
                "interest_rate": l.interest_rate,
                "interest_accrued": l.interest_accrued(),
                "total_due": l.total_due(),
                "total_repaid": l.total_repaid(),
                "outstanding": l.outstanding(),
                "payment_frequency": l.payment_frequency,
                "emis_paid": l.emis_paid() if l.payment_frequency == "monthly" else None,
                "emis_left": l.emis_left() if l.payment_frequency == "monthly" else None,
                "total_emi": l.total_emi if l.payment_frequency == "monthly" else None,
                "date_issued": l.date_issued.isoformat() if l.date_issued else None,
                "due_date": l.due_date.isoformat() if l.due_date else None,
                "notes": l.notes,
            })
        return {
            "count": len(rows),
            "total_outstanding": round(sum(r["outstanding"] for r in rows), 2),
            "loans": rows,
        }

    def tool_list_leads(args):
        deal_status = (args.get("deal_status") or "").strip()
        location = (args.get("location") or "").strip()
        q = (args.get("q") or "").strip()

        query = Lead.query.order_by(Lead.created_at.desc())
        if deal_status:
            query = query.filter(func.lower(Lead.deal_status) == deal_status.lower())
        if q:
            query = query.filter(Lead.name.ilike(f"%{q}%"))
        leads = query.all()
        if location:
            leads = [l for l in leads if l.location and location.lower() in l.location.name.lower()]

        return {"count": len(leads), "leads": [l.to_dict() for l in leads]}

    def tool_add_lead(args):
        name = (args.get("name") or "").strip()
        if not name:
            raise ValueError("Lead name is required.")

        loc_name = (args.get("location") or "").strip()
        location_id = None
        if loc_name:
            loc = Location.query.filter(func.lower(Location.name) == loc_name.lower()).first()
            if not loc:
                loc = Location(name=loc_name)
                db.session.add(loc)
                db.session.flush()
            location_id = loc.id

        valid_statuses = ["Need To Visit", "In Discussion", "Deal Closed", "Deal Rejected"]
        raw_status = (args.get("deal_status") or "").strip()
        deal_status = "Need To Visit"
        if raw_status:
            matched = next((s for s in valid_statuses if s.lower() == raw_status.lower()), None)
            deal_status = matched or raw_status

        lead = Lead(
            name=name,
            location_id=location_id,
            deal_status=deal_status,
            address=(args.get("address") or "").strip() or None,
            google_maps_link=(args.get("google_maps_link") or "").strip() or None,
            indiamart_link=(args.get("indiamart_link") or "").strip() or None,
            comments=(args.get("comments") or "").strip() or None,
        )
        db.session.add(lead)
        db.session.commit()
        return {"status": "created", "lead": lead.to_dict()}

    def tool_get_price_history(args):
        p = _find_product(args.get("product_id"), args.get("product_name"))
        client_name = (args.get("client_name") or "").strip()
        vendor_name = (args.get("vendor_name") or "").strip()
        limit = min(int(args.get("limit") or 15), 50)

        sq = db.session.query(SaleItem, Sale).join(Sale).filter(SaleItem.product_id == p.id)
        if client_name:
            sq = sq.filter(Sale.client_name.ilike(f"%{client_name}%"))
        sales_rows = sq.order_by(Sale.date.desc()).limit(limit).all()

        pq = db.session.query(PurchaseItem, Purchase).join(Purchase).filter(PurchaseItem.product_id == p.id)
        if vendor_name:
            pq = pq.filter(Purchase.vendor_name.ilike(f"%{vendor_name}%"))
        purchase_rows = pq.order_by(Purchase.date.desc()).limit(limit).all()

        return {
            "product_id": p.id,
            "product_name": p.name,
            "recent_sales": [
                {
                    "sale_id": s.id,
                    "date": s.date.isoformat(),
                    "client": s.client_name,
                    "qty_kg": round(sale_item_actual_kg(it), 2),
                    "cost_rate": it.cost_rate_per_kg or 0,
                    "selling_rate": it.selling_rate_per_kg or 0,
                }
                for it, s in sales_rows
            ],
            "recent_purchases": [
                {
                    "purchase_id": pur.id,
                    "date": pur.date.isoformat(),
                    "vendor": pur.vendor_name,
                    "qty_kg": round(it.quantity_kg or 0, 2),
                    "rate_per_kg": it.rate_per_kg or 0,
                }
                for it, pur in purchase_rows
            ],
        }

    # ------------------------------------------------------------------
    # Tool Registry (Schemas + Handlers)
    # ------------------------------------------------------------------
    TOOLS = [
        (
            "get_dashboard_summary",
            "Get business dashboard overview: financial year sales/cost/profit, current month P&L (profit before expenses, given vs not-yet-given expenses), working capital (receivables, stock value, bank balance, cash in hand, payables), and loans summary.",
            {
                "type": "object",
                "properties": {
                    "fy": {"type": "string", "description": "Optional financial year like '26-27' or '25-26'. Defaults to current FY."}
                },
                "additionalProperties": False,
            },
            tool_get_dashboard_summary,
        ),
        (
            "get_monthly_performance",
            "Get month-by-month performance breakdown: qty, sales, cost, freight, profit before expenses, given expenses, not-yet-given expenses, net profit, and overall totals.",
            {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Number of recent months to return (default 24)."}
                },
                "additionalProperties": False,
            },
            tool_get_monthly_performance,
        ),
        (
            "list_sales",
            "List and filter sales invoices with line items, profit/loss, payments received, and balance due.",
            {
                "type": "object",
                "properties": {
                    "client_name": {"type": "string", "description": "Filter by partial or full client name."},
                    "month": {"type": "string", "description": "Filter by YYYY-MM month."},
                    "start_date": {"type": "string", "description": "Start date YYYY-MM-DD."},
                    "end_date": {"type": "string", "description": "End date YYYY-MM-DD."},
                    "sale_type": {"type": "string", "description": "Filter by sale type: 'bill', 'cash', or 'black_bill'."},
                    "payment_status": {"type": "string", "description": "Filter by 'paid', 'partial', or 'unpaid'."},
                    "limit": {"type": "integer", "description": "Max records to return (default 50, max 200)."},
                },
                "additionalProperties": False,
            },
            tool_list_sales,
        ),
        (
            "get_sales_outstanding",
            "Get all clients with non-zero receivable balances (opening balance + sales - payments received).",
            {"type": "object", "properties": {}, "additionalProperties": False},
            tool_get_sales_outstanding,
        ),
        (
            "get_payment_aging",
            "Get unpaid sales invoices grouped by overdue age buckets (0-15, 16-30, 31+ days).",
            {"type": "object", "properties": {}, "additionalProperties": False},
            tool_get_payment_aging,
        ),
        (
            "get_party_profitability",
            "Get total revenue, loaded cost, profit, margin percentage, and quantity sold per client.",
            {"type": "object", "properties": {}, "additionalProperties": False},
            tool_get_party_profitability,
        ),
        (
            "get_party_reorder_trends",
            "Get client reorder intervals, last order date, expected next order date, and Overdue/Due Soon status.",
            {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "description": "Optional filter: 'Overdue', 'Due Soon', or 'Normal'."}
                },
                "additionalProperties": False,
            },
            tool_get_party_reorder_trends,
        ),
        (
            "get_black_bill_report",
            "Get summary of black_bill sales aggregated by product along with current stock levels.",
            {"type": "object", "properties": {}, "additionalProperties": False},
            tool_get_black_bill_report,
        ),
        (
            "get_monthly_product_pivot",
            "Get client-by-product quantity (kg) pivot breakdown for a specific month.",
            {
                "type": "object",
                "properties": {
                    "month": {"type": "string", "description": "Month in YYYY-MM format (defaults to current month)."}
                },
                "additionalProperties": False,
            },
            tool_get_monthly_product_pivot,
        ),
        (
            "list_parties",
            "List clients, vendors, and other parties with contact details, GST, and opening balances.",
            {
                "type": "object",
                "properties": {
                    "role": {"type": "string", "description": "'all', 'client', 'vendor', or 'other'."},
                    "q": {"type": "string", "description": "Optional name search."},
                    "active_only": {"type": "boolean", "description": "Only active parties (default true)."},
                },
                "additionalProperties": False,
            },
            tool_list_parties,
        ),
        (
            "get_party_ledger",
            "Get complete account statement / ledger with running balance for a specific client, vendor, or combined party.",
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Client or vendor name (supports partial match)."},
                    "party_type": {"type": "string", "description": "'client' (default), 'vendor', or 'combined'."},
                    "month": {"type": "string", "description": "Optional YYYY-MM filter with automatic carry-forward opening balance."},
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            tool_get_party_ledger,
        ),
        (
            "list_purchases",
            "List and filter vendor purchases with line items, total cost, payments made, and balance due.",
            {
                "type": "object",
                "properties": {
                    "vendor_name": {"type": "string", "description": "Filter by partial or full vendor name."},
                    "month": {"type": "string", "description": "Filter by YYYY-MM month."},
                    "start_date": {"type": "string", "description": "Start date YYYY-MM-DD."},
                    "end_date": {"type": "string", "description": "End date YYYY-MM-DD."},
                    "payment_status": {"type": "string", "description": "Filter by 'paid', 'partial', or 'unpaid'."},
                    "limit": {"type": "integer", "description": "Max records to return (default 50, max 200)."},
                },
                "additionalProperties": False,
            },
            tool_list_purchases,
        ),
        (
            "get_vendor_dues",
            "Get all vendors with outstanding payable balances.",
            {"type": "object", "properties": {}, "additionalProperties": False},
            tool_get_vendor_dues,
        ),
        (
            "get_payments_flow",
            "Get payments received from clients vs payments sent to vendors and net cash flow.",
            {
                "type": "object",
                "properties": {
                    "month": {"type": "string", "description": "Optional YYYY-MM month filter (omit for all time)."},
                    "party_name": {"type": "string", "description": "Optional client/vendor name filter."},
                },
                "additionalProperties": False,
            },
            tool_get_payments_flow,
        ),
        (
            "list_products",
            "List all chemical products with current stock (kg), minimum stock alert threshold, valuation rate, and rate-wise batches.",
            {
                "type": "object",
                "properties": {
                    "low_stock_only": {"type": "boolean", "description": "If true, return only products at or below minimum stock."}
                },
                "additionalProperties": False,
            },
            tool_list_products,
        ),
        (
            "get_product_ledger",
            "Get stock movement history (purchases, sales, and wastage) with running stock balance and batch breakdown for a product.",
            {
                "type": "object",
                "properties": {
                    "product_id": {"type": "integer", "description": "Product ID."},
                    "product_name": {"type": "string", "description": "Product name (partial or exact)."},
                    "month": {"type": "string", "description": "Optional YYYY-MM filter."},
                },
                "additionalProperties": False,
            },
            tool_get_product_ledger,
        ),
        (
            "list_expenses",
            "List and filter expenses by category, month, start/end date, Given vs Not-Yet-Given status, or search text.",
            {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Exact category name."},
                    "month": {"type": "string", "description": "Filter by YYYY-MM month."},
                    "start_date": {"type": "string", "description": "Start date YYYY-MM-DD."},
                    "end_date": {"type": "string", "description": "End date YYYY-MM-DD."},
                    "is_given": {"type": "boolean", "description": "Filter by paid/given status (true=Given, false=Not Yet Given)."},
                    "q": {"type": "string", "description": "Search in category or description."},
                    "limit": {"type": "integer", "description": "Max records (default 100, max 300)."},
                },
                "additionalProperties": False,
            },
            tool_list_expenses,
        ),
        (
            "get_expense_analysis",
            "Get category-wise expense breakdown for a month with Given and Not Yet Given bifurcation.",
            {
                "type": "object",
                "properties": {
                    "month": {"type": "string", "description": "Month in YYYY-MM format (defaults to current month)."}
                },
                "additionalProperties": False,
            },
            tool_get_expense_analysis,
        ),
        (
            "get_cash_ledger",
            "Get current cash in hand and date-grouped cash ledger with daily Opening, Received, Used, Closing balances and entries.",
            {
                "type": "object",
                "properties": {
                    "month": {"type": "string", "description": "Optional YYYY-MM month filter."},
                    "transaction_type": {"type": "string", "description": "Optional 'Received' or 'Used' filter."},
                    "limit_days": {"type": "integer", "description": "Max number of recent days to return (default 30, max 120)."},
                },
                "additionalProperties": False,
            },
            tool_get_cash_ledger,
        ),
        (
            "list_credit_card_expenses",
            "List credit card transactions with configured billing cycle window, billing month, status, and whether copied to Expenses.",
            {
                "type": "object",
                "properties": {
                    "billing_month": {"type": "string", "description": "Optional billing month YYYY-MM."},
                    "card": {"type": "string", "description": "Optional card bank filter."},
                    "status": {"type": "string", "description": "Optional 'unbilled', 'billed', or 'paid'."},
                    "copied": {"type": "boolean", "description": "Optional filter: true=copied to expenses, false=not yet copied."},
                },
                "additionalProperties": False,
            },
            tool_list_credit_card_expenses,
        ),
        (
            "list_employees_and_salaries",
            "List employees with monthly salary, amount paid in a given month, remaining salary due, and recurring fixed expenses.",
            {
                "type": "object",
                "properties": {
                    "month": {"type": "string", "description": "Month in YYYY-MM format (defaults to current month)."}
                },
                "additionalProperties": False,
            },
            tool_list_employees_and_salaries,
        ),
        (
            "list_loans",
            "List loans given or taken with principal, interest accrued, total repaid, outstanding balance, and EMI progress.",
            {
                "type": "object",
                "properties": {
                    "loan_type": {"type": "string", "description": "'all' (default), 'given', or 'taken'."},
                    "status": {"type": "string", "description": "'active' (default), 'closed', or 'all'."},
                },
                "additionalProperties": False,
            },
            tool_list_loans,
        ),
        (
            "list_leads",
            "List sales leads pipeline filtered by deal status, location, or name.",
            {
                "type": "object",
                "properties": {
                    "deal_status": {"type": "string", "description": "Optional deal status filter."},
                    "location": {"type": "string", "description": "Optional location name filter."},
                    "q": {"type": "string", "description": "Optional lead name search."},
                },
                "additionalProperties": False,
            },
            tool_list_leads,
        ),
        (
            "add_lead",
            "Create a new sales lead in the leads pipeline (auto-creates location if new).",
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Lead or company name (required)."},
                    "location": {"type": "string", "description": "Optional location/city name (matches existing or creates new)."},
                    "deal_status": {
                        "type": "string",
                        "enum": ["Need To Visit", "In Discussion", "Deal Closed", "Deal Rejected"],
                        "description": "Deal status (defaults to 'Need To Visit').",
                    },
                    "address": {"type": "string", "description": "Optional street address."},
                    "google_maps_link": {"type": "string", "description": "Optional Google Maps URL."},
                    "indiamart_link": {"type": "string", "description": "Optional IndiaMART profile URL."},
                    "comments": {"type": "string", "description": "Optional notes or follow-up details."},
                },
                "required": ["name"],
                "additionalProperties": False,
            },
            tool_add_lead,
        ),
        (
            "get_price_history",
            "Get recent selling and purchase price history for a product.",
            {
                "type": "object",
                "properties": {
                    "product_id": {"type": "integer", "description": "Product ID."},
                    "product_name": {"type": "string", "description": "Product name (partial or exact)."},
                    "client_name": {"type": "string", "description": "Optional client name filter."},
                    "vendor_name": {"type": "string", "description": "Optional vendor name filter."},
                    "limit": {"type": "integer", "description": "Max recent sales & purchases each (default 15, max 50)."},
                },
                "additionalProperties": False,
            },
            tool_get_price_history,
        ),
    ]

    TOOL_MAP = {name: handler for name, _, _, handler in TOOLS}
    TOOL_DEFINITIONS = [
        {
            "name": name,
            "description": desc,
            "inputSchema": schema,
            "annotations": READ_ONLY_ANNOTATIONS,
        }
        for name, desc, schema, _ in TOOLS
    ]

    def _handle_jsonrpc_message(msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
            return _rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Invalid JSON-RPC 2.0 request")

        method = msg["method"]
        params = msg.get("params") or {}
        has_id = "id" in msg and msg["id"] is not None
        req_id = msg.get("id")

        # Notifications (no id) — acknowledge with None so caller returns 202
        if not has_id:
            return None

        if method == "initialize":
            req_ver = params.get("protocolVersion")
            proto_ver = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            return _rpc_result(req_id, {
                "protocolVersion": proto_ver,
                "capabilities": {
                    "tools": {"listChanged": False},
                },
                "serverInfo": {
                    "name": "mayachem-mcp",
                    "version": "1.0.0",
                },
                "instructions": "MCP server for MayaChem (HCL Sales Ledger). Use these tools to query sales, purchases, parties, ledgers, inventory, expenses, cash ledger, credit cards, employees, loans, and leads, or add new leads with add_lead.",
            })

        if method == "ping":
            return _rpc_result(req_id, {})

        if method == "tools/list":
            return _rpc_result(req_id, {"tools": TOOL_DEFINITIONS})

        if method == "resources/list":
            return _rpc_result(req_id, {"resources": []})

        if method == "prompts/list":
            return _rpc_result(req_id, {"prompts": []})

        if method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments") or {}
            handler = TOOL_MAP.get(tool_name)
            if not handler:
                return _rpc_error(req_id, -32602, f"Unknown tool: {tool_name}")
            try:
                data = handler(tool_args)
                return _rpc_result(req_id, {
                    "content": [
                        {"type": "text", "text": json.dumps(data, indent=2, default=str)}
                    ],
                    "isError": False,
                })
            except Exception as exc:
                return _rpc_result(req_id, {
                    "content": [{"type": "text", "text": f"Error executing {tool_name}: {exc}"}],
                    "isError": True,
                })

        return _rpc_error(req_id, -32601, f"Method not found: {method}")

    @bp.route("/mcp", methods=["POST", "GET", "DELETE", "OPTIONS"])
    def mcp_endpoint():
        if request.method == "OPTIONS":
            resp = Response("", status=204)
            for k, v in _cors_headers().items():
                resp.headers[k] = v
            return resp

        ok, status_code, err_msg = _check_auth()
        if not ok:
            return _json_response({"error": err_msg}, status=status_code)

        if request.method == "DELETE":
            resp = Response("", status=204)
            for k, v in _cors_headers().items():
                resp.headers[k] = v
            return resp

        if request.method == "GET":
            # Per MCP Streamable HTTP spec, return 405 if SSE stream is not offered
            if "text/event-stream" in (request.headers.get("Accept") or ""):
                resp = Response("", status=405)
                resp.headers["Allow"] = "POST, DELETE, OPTIONS"
                for k, v in _cors_headers().items():
                    resp.headers[k] = v
                return resp
            return _json_response({
                "name": "mayachem-mcp",
                "version": "1.0.0",
                "read_only": True,
                "tool_count": len(TOOL_DEFINITIONS),
                "endpoint": "/mcp",
            })

        # POST JSON-RPC 2.0 (single message or batch)
        payload = request.get_json(silent=True)
        if payload is None:
            return _json_response(_rpc_error(None, -32700, "Parse error: invalid JSON body"), status=400)

        if isinstance(payload, list):
            responses = []
            for item in payload:
                res = _handle_jsonrpc_message(item)
                if res is not None:
                    responses.append(res)
            if not responses:
                resp = Response("", status=202)
                for k, v in _cors_headers().items():
                    resp.headers[k] = v
                return resp
            return _json_response(responses, status=200)

        res = _handle_jsonrpc_message(payload)
        if res is None:
            resp = Response("", status=202)
            for k, v in _cors_headers().items():
                resp.headers[k] = v
            return resp
        return _json_response(res, status=200)

    return bp
