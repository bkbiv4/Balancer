from __future__ import annotations

import sqlite3
import shutil
from datetime import date
from pathlib import Path

import pandas as pd

from data import load_workbook_data


SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY, date TEXT NOT NULL, name TEXT NOT NULL, amount REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('Upcoming','Pending','Paid','Skipped')),
    paid_date TEXT, source TEXT NOT NULL DEFAULT 'manual', notes TEXT
);
CREATE TABLE IF NOT EXISTS debt_accounts (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, balance REAL NOT NULL DEFAULT 0,
    credit_limit REAL, interest_rate REAL, minimum_payment REAL, due_day TEXT
);
CREATE TABLE IF NOT EXISTS bill_rules (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, amount REAL NOT NULL, due_day INTEGER NOT NULL,
    frequency TEXT NOT NULL DEFAULT 'Monthly', autopay INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1, end_date TEXT
);
CREATE TABLE IF NOT EXISTS bill_instances (
    id INTEGER PRIMARY KEY, bill_rule_id INTEGER NOT NULL REFERENCES bill_rules(id),
    due_date TEXT NOT NULL, name TEXT NOT NULL, amount REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('Upcoming','Pending','Paid','Skipped')) DEFAULT 'Upcoming',
    paid_date TEXT, actual_amount REAL,
    UNIQUE(bill_rule_id, due_date)
);
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, account_type TEXT NOT NULL,
    current_balance REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS paychecks (
    id INTEGER PRIMARY KEY, pay_date TEXT NOT NULL, gross REAL NOT NULL, net REAL NOT NULL,
    taxes REAL NOT NULL, retirement_401k REAL NOT NULL, pretax_other REAL NOT NULL,
    posttax_deductions REAL NOT NULL, source_file TEXT NOT NULL UNIQUE
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize(path: str | Path, workbook_path: str | Path | None = None) -> bool:
    """Create storage. Returns True when the workbook was imported for the first time."""
    with connect(path) as connection:
        connection.executescript(SCHEMA)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(debt_accounts)")}
        if "debt_type" not in columns:
            connection.execute("ALTER TABLE debt_accounts ADD COLUMN debt_type TEXT NOT NULL DEFAULT 'Credit Card'")
        for column, definition in {
            "active": "INTEGER NOT NULL DEFAULT 1", "extra_priority": "INTEGER NOT NULL DEFAULT 99",
            "statement_balance": "REAL", "statement_date": "TEXT", "promo_apr_end": "TEXT", "notes": "TEXT",
        }.items():
            if column not in columns:
                connection.execute(f"ALTER TABLE debt_accounts ADD COLUMN {column} {definition}")
        bill_columns = {row[1] for row in connection.execute("PRAGMA table_info(bill_rules)")}
        if "end_date" not in bill_columns:
            connection.execute("ALTER TABLE bill_rules ADD COLUMN end_date TEXT")
        instance_columns = {row[1] for row in connection.execute("PRAGMA table_info(bill_instances)")}
        if "applied_principal" not in instance_columns:
            connection.execute("ALTER TABLE bill_instances ADD COLUMN applied_principal REAL NOT NULL DEFAULT 0")
        transaction_columns = {row[1] for row in connection.execute("PRAGMA table_info(transactions)")}
        if "category" not in transaction_columns:
            connection.execute("ALTER TABLE transactions ADD COLUMN category TEXT NOT NULL DEFAULT 'Uncategorized'")
        count = connection.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    if count or not workbook_path or not Path(workbook_path).exists():
        return False
    imported = load_workbook_data(workbook_path)
    transactions = imported["transactions"].copy()
    today = pd.Timestamp.today().normalize()
    status = transactions["paid"].str.lower().map({"yes": "Paid", "no": "Pending"}).fillna("Upcoming")
    status = status.where(transactions["date"] <= today, "Upcoming")
    rows = [
        (item.date.strftime("%Y-%m-%d"), item.name, float(item.amount), item.status,
         item.date.strftime("%Y-%m-%d") if item.status == "Paid" else None, "excel import")
        for item in transactions.assign(status=status).itertuples(index=False)
    ]
    debt = imported["debt"].copy()
    with connect(path) as connection:
        connection.executemany(
            "INSERT INTO transactions(date,name,amount,status,paid_date,source) VALUES (?,?,?,?,?,?)", rows
        )
        connection.executemany(
            "INSERT OR REPLACE INTO debt_accounts(name,balance,credit_limit,interest_rate,minimum_payment,due_day,debt_type) VALUES (?,?,?,?,?,?,?)",
            [(*tuple(row), "Credit Card") for row in debt[["name", "balance", "limit", "interest_rate", "minimum_payment", "due_day"]].itertuples(index=False, name=None)],
        )
    return True


def dataframe(path: str | Path, query: str, params: tuple = ()) -> pd.DataFrame:
    with connect(path) as connection:
        return pd.read_sql_query(query, connection, params=params, parse_dates=["date", "due_date", "paid_date"])


def create_bill_rule(path: str | Path, name: str, amount: float, due_day: int, autopay: bool, end_date: date | None = None) -> None:
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO bill_rules(name,amount,due_day,autopay,end_date) VALUES (?,?,?,?,?)",
            (name.strip(), amount, due_day, int(autopay), end_date.isoformat() if end_date else None),
        )


def adopt_recurring_candidate(path: str | Path, name: str, amount: float, due_day: int, end_date: date | None = None) -> None:
    """Create a rule and retire future imported copies to prevent forecast duplicates."""
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO bill_rules(name,amount,due_day,autopay,end_date) VALUES (?,?,?,0,?)",
            (name.strip(), amount, due_day, end_date.isoformat() if end_date else None),
        )
        connection.execute(
            "UPDATE transactions SET status='Skipped', source='replaced by bill rule' WHERE lower(name)=lower(?) AND date>=? AND status!='Paid'",
            (name.strip(), date.today().replace(day=1).isoformat()),
        )


def create_debt_account(
    path: str | Path, name: str, debt_type: str, balance: float, interest_rate: float,
    minimum_payment: float, due_day: int, credit_limit: float | None = None,
) -> None:
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO debt_accounts(name,balance,credit_limit,interest_rate,minimum_payment,due_day,debt_type) VALUES (?,?,?,?,?,?,?)",
            (name.strip(), balance, credit_limit, interest_rate, minimum_payment, str(due_day), debt_type),
        )


def accounts(path: str | Path) -> pd.DataFrame:
    return dataframe(path, "SELECT * FROM accounts ORDER BY account_type, name")


def create_account(path: str | Path, name: str, account_type: str, current_balance: float) -> None:
    with connect(path) as connection:
        connection.execute("INSERT INTO accounts(name,account_type,current_balance) VALUES (?,?,?)", (name.strip(), account_type, current_balance))


def update_transaction_category(path: str | Path, transaction_id: int, category: str) -> None:
    with connect(path) as connection:
        connection.execute("UPDATE transactions SET category=? WHERE id=?", (category, transaction_id))


def update_card(path: str | Path, card_id: int, balance: float, credit_limit: float, rate: float, minimum: float, due_day: int, priority: int, statement_balance: float | None, statement_date: date | None, promo_apr_end: date | None, notes: str, active: bool) -> None:
    with connect(path) as connection:
        connection.execute(
            "UPDATE debt_accounts SET balance=?,credit_limit=?,interest_rate=?,minimum_payment=?,due_day=?,extra_priority=?,statement_balance=?,statement_date=?,promo_apr_end=?,notes=?,active=? WHERE id=?",
            (balance,credit_limit,rate,minimum,str(due_day),priority,statement_balance,statement_date.isoformat() if statement_date else None,promo_apr_end.isoformat() if promo_apr_end else None,notes,int(active),card_id),
        )


def record_card_payment(path: str | Path, card_id: int, amount: float) -> None:
    with connect(path) as connection:
        card = connection.execute("SELECT * FROM debt_accounts WHERE id=?", (card_id,)).fetchone()
        if not card:
            return
        connection.execute("UPDATE debt_accounts SET balance=MAX(0,balance-?) WHERE id=?", (amount, card_id))
        connection.execute("INSERT INTO transactions(date,name,amount,status,paid_date,source,category) VALUES (?,?,?,?,?,?,?)", (date.today().isoformat(), f"{card['name']} payment", -amount, "Paid", date.today().isoformat(), "card payment", "Debt"))


def rules(path: str | Path) -> pd.DataFrame:
    return dataframe(path, "SELECT * FROM bill_rules ORDER BY active DESC, name")


def update_bill_rule(path: str | Path, rule_id: int, amount: float, due_day: int, end_date: date | None, active: bool) -> None:
    with connect(path) as connection:
        connection.execute("UPDATE bill_rules SET amount=?, due_day=?, end_date=?, active=? WHERE id=?", (amount, due_day, end_date.isoformat() if end_date else None, int(active), rule_id))
        connection.execute("DELETE FROM bill_instances WHERE bill_rule_id=? AND due_date>=? AND status='Upcoming'", (rule_id, date.today().replace(day=1).isoformat()))


def backup_database(path: str | Path, destination: str | Path) -> None:
    shutil.copy2(path, destination)


def import_paychecks(path: str | Path, rows: list[tuple]) -> int:
    with connect(path) as connection:
        before = connection.total_changes
        connection.executemany(
            "INSERT OR IGNORE INTO paychecks(pay_date,gross,net,taxes,retirement_401k,pretax_other,posttax_deductions,source_file) VALUES (?,?,?,?,?,?,?,?)",
            rows,
        )
        return connection.total_changes - before


def paychecks(path: str | Path) -> pd.DataFrame:
    return dataframe(path, "SELECT * FROM paychecks ORDER BY pay_date DESC")


def generate_bill_instances(path: str | Path, start: date, months: int = 15) -> None:
    start_month = pd.Timestamp(start).replace(day=1)
    with connect(path) as connection:
        rules = connection.execute("SELECT * FROM bill_rules WHERE active=1").fetchall()
        for offset in range(months):
            month = start_month + pd.DateOffset(months=offset)
            for rule in rules:
                due_date = month.replace(day=min(rule["due_day"], calendar_month_end(month))).date().isoformat()
                if rule["end_date"] and due_date > rule["end_date"]:
                    continue
                connection.execute(
                    "INSERT OR IGNORE INTO bill_instances(bill_rule_id,due_date,name,amount,status) VALUES (?,?,?,?,?)",
                    (rule["id"], due_date, rule["name"], -abs(rule["amount"]), "Upcoming"),
                )


def calendar_month_end(month: pd.Timestamp) -> int:
    return int((month + pd.offsets.MonthEnd(0)).day)


def update_bill_status(path: str | Path, instance_id: int, status: str, actual_amount: float | None = None) -> None:
    paid_date = date.today().isoformat() if status == "Paid" else None
    with connect(path) as connection:
        instance = connection.execute("SELECT * FROM bill_instances WHERE id=?", (instance_id,)).fetchone()
        if not instance:
            return
        amount = abs(actual_amount if actual_amount is not None else (instance["actual_amount"] or instance["amount"]))
        debt_account = connection.execute("SELECT * FROM debt_accounts WHERE lower(name)=lower(?)", (instance["name"],)).fetchone()
        if debt_account and status == "Paid" and instance["applied_principal"] == 0:
            principal = amount if debt_account["debt_type"] == "Credit Card" else max(0, amount - debt_account["balance"] * (debt_account["interest_rate"] or 0) / 12)
            connection.execute("UPDATE debt_accounts SET balance=MAX(0,balance-?) WHERE id=?", (principal, debt_account["id"]))
            connection.execute("UPDATE bill_instances SET applied_principal=? WHERE id=?", (principal, instance_id))
        elif debt_account and status != "Paid" and instance["applied_principal"] > 0:
            connection.execute("UPDATE debt_accounts SET balance=balance+? WHERE id=?", (instance["applied_principal"], debt_account["id"]))
            connection.execute("UPDATE bill_instances SET applied_principal=0 WHERE id=?", (instance_id,))
        connection.execute(
            "UPDATE bill_instances SET status=?, paid_date=?, actual_amount=COALESCE(?, actual_amount) WHERE id=?",
            (status, paid_date, actual_amount, instance_id),
        )


def update_transaction_status(path: str | Path, transaction_id: int, status: str) -> None:
    paid_date = date.today().isoformat() if status == "Paid" else None
    with connect(path) as connection:
        connection.execute(
            "UPDATE transactions SET status=?, paid_date=? WHERE id=?",
            (status, paid_date, transaction_id),
        )


def delete_event(path: str | Path, event_id: int, record_type: str) -> None:
    table = "bill_instances" if record_type == "bill" else "transactions"
    with connect(path) as connection:
        connection.execute(f"DELETE FROM {table} WHERE id=?", (event_id,))


def retire_duplicate_imported_bill_copies(path: str | Path) -> int:
    """Retire imported current/future copies replaced by active bill rules."""
    start = date.today().replace(day=1).isoformat()
    with connect(path) as connection:
        result = connection.execute(
            """
            UPDATE transactions SET status='Skipped', source='replaced by bill rule'
            WHERE source='excel import' AND date>=? AND status!='Paid'
              AND lower(name) IN (SELECT lower(name) FROM bill_rules WHERE active=1)
            """,
            (start,),
        )
    return result.rowcount


def recurring_candidates(path: str | Path) -> pd.DataFrame:
    """Find regularly occurring negative transactions suitable for bill rules."""
    imported = dataframe(
        path,
        "SELECT date, name, amount, status FROM transactions WHERE amount < 0 AND status != 'Skipped' AND source='excel import'",
    )
    existing = dataframe(path, "SELECT lower(name) AS name FROM bill_rules")
    existing_names = set(existing.name) if not existing.empty else set()
    rows = []
    for name, group in imported.groupby("name"):
        group = group.drop_duplicates(subset=["date", "amount"]).sort_values("date")
        has_upcoming = ((group["status"] == "Upcoming") & (group["date"] >= pd.Timestamp.today().normalize())).any()
        if not has_upcoming:
            continue
        months = group.date.dt.to_period("M").nunique()
        if months < 4 or name.lower() in existing_names:
            continue
        amounts = group.amount.abs()
        amount = float(amounts.median())
        variability = float((amounts - amount).abs().median() / amount) if amount else 1
        days = group.date.dt.day
        day_spread = float(days.std()) if len(days) > 1 else 99
        if variability <= 0.12 and day_spread <= 5:
            rows.append({
                "name": name, "monthly_amount": amount, "due_day": int(days.median()),
                "months_seen": months, "last_seen": group.date.max(),
            })
    return pd.DataFrame(rows).sort_values(["months_seen", "monthly_amount"], ascending=[False, False]) if rows else pd.DataFrame(columns=["name", "monthly_amount", "due_day", "months_seen", "last_seen"])


def events(path: str | Path) -> pd.DataFrame:
    imported = dataframe(path, "SELECT id, date, name, amount, status, paid_date, source, category, 'transaction' AS record_type FROM transactions")
    bills = dataframe(path, "SELECT id, due_date AS date, name, COALESCE(actual_amount,amount) AS amount, status, paid_date, 'bill rule' AS source, 'Bills' AS category, 'bill' AS record_type FROM bill_instances")
    return pd.concat([imported, bills], ignore_index=True).sort_values("date")


def debt(path: str | Path, debt_type: str | None = None) -> pd.DataFrame:
    query, params = "SELECT * FROM debt_accounts WHERE active=1", ()
    if debt_type:
        query += " AND debt_type=?"
        params = (debt_type,)
    frame = dataframe(path, query + " ORDER BY balance DESC", params)
    frame["utilization"] = (frame["balance"] / frame["credit_limit"]).where(frame["credit_limit"] > 0)
    frame["monthly_interest"] = frame["balance"] * frame["interest_rate"].fillna(0) / 12
    return frame


def loan_payment_summary(path: str | Path) -> pd.DataFrame:
    loans = debt(path, "Loan")
    start = date.today().replace(day=1).isoformat()
    with connect(path) as connection:
        counts = []
        for loan in loans.itertuples():
            source_count = connection.execute(
                "SELECT COUNT(*) FROM transactions WHERE lower(name)=lower(?) AND date>=? AND source='replaced by bill rule'",
                (loan.name, start),
            ).fetchone()[0]
            bill_count = connection.execute(
                "SELECT COUNT(*) FROM bill_instances WHERE lower(name)=lower(?) AND due_date>=? AND status!='Skipped'",
                (loan.name, start),
            ).fetchone()[0]
            counts.append(source_count or bill_count)
    loans["payments_remaining"] = counts
    return loans
