from __future__ import annotations

import sqlite3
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
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS bill_instances (
    id INTEGER PRIMARY KEY, bill_rule_id INTEGER NOT NULL REFERENCES bill_rules(id),
    due_date TEXT NOT NULL, name TEXT NOT NULL, amount REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('Upcoming','Pending','Paid','Skipped')) DEFAULT 'Upcoming',
    paid_date TEXT, actual_amount REAL,
    UNIQUE(bill_rule_id, due_date)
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


def create_bill_rule(path: str | Path, name: str, amount: float, due_day: int, autopay: bool) -> None:
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO bill_rules(name,amount,due_day,autopay) VALUES (?,?,?,?)",
            (name.strip(), amount, due_day, int(autopay)),
        )


def adopt_recurring_candidate(path: str | Path, name: str, amount: float, due_day: int) -> None:
    """Create a rule and retire future imported copies to prevent forecast duplicates."""
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO bill_rules(name,amount,due_day,autopay) VALUES (?,?,?,0)",
            (name.strip(), amount, due_day),
        )
        connection.execute(
            "UPDATE transactions SET status='Skipped' WHERE lower(name)=lower(?) AND date>=? AND status!='Paid'",
            (name.strip(), date.today().isoformat()),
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


def generate_bill_instances(path: str | Path, start: date, months: int = 15) -> None:
    start_month = pd.Timestamp(start).replace(day=1)
    with connect(path) as connection:
        rules = connection.execute("SELECT * FROM bill_rules WHERE active=1").fetchall()
        for offset in range(months):
            month = start_month + pd.DateOffset(months=offset)
            for rule in rules:
                due_date = month.replace(day=min(rule["due_day"], calendar_month_end(month))).date().isoformat()
                connection.execute(
                    "INSERT OR IGNORE INTO bill_instances(bill_rule_id,due_date,name,amount,status) VALUES (?,?,?,?,?)",
                    (rule["id"], due_date, rule["name"], -abs(rule["amount"]), "Upcoming"),
                )


def calendar_month_end(month: pd.Timestamp) -> int:
    return int((month + pd.offsets.MonthEnd(0)).day)


def update_bill_status(path: str | Path, instance_id: int, status: str, actual_amount: float | None = None) -> None:
    paid_date = date.today().isoformat() if status == "Paid" else None
    with connect(path) as connection:
        connection.execute(
            "UPDATE bill_instances SET status=?, paid_date=?, actual_amount=COALESCE(?, actual_amount) WHERE id=?",
            (status, paid_date, actual_amount, instance_id),
        )


def recurring_candidates(path: str | Path) -> pd.DataFrame:
    """Find regularly occurring negative transactions suitable for bill rules."""
    imported = dataframe(
        path,
        "SELECT date, name, amount FROM transactions WHERE amount < 0 AND status != 'Skipped' AND source='excel import'",
    )
    existing = dataframe(path, "SELECT lower(name) AS name FROM bill_rules")
    existing_names = set(existing.name) if not existing.empty else set()
    rows = []
    for name, group in imported.groupby("name"):
        group = group.drop_duplicates(subset=["date", "amount"]).sort_values("date")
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
    imported = dataframe(path, "SELECT id, date, name, amount, status, paid_date, source, 'transaction' AS record_type FROM transactions")
    bills = dataframe(path, "SELECT id, due_date AS date, name, COALESCE(actual_amount,amount) AS amount, status, paid_date, 'bill rule' AS source, 'bill' AS record_type FROM bill_instances")
    return pd.concat([imported, bills], ignore_index=True).sort_values("date")


def debt(path: str | Path, debt_type: str | None = None) -> pd.DataFrame:
    query, params = "SELECT * FROM debt_accounts", ()
    if debt_type:
        query += " WHERE debt_type=?"
        params = (debt_type,)
    frame = dataframe(path, query + " ORDER BY balance DESC", params)
    frame["utilization"] = (frame["balance"] / frame["credit_limit"]).where(frame["credit_limit"] > 0)
    frame["monthly_interest"] = frame["balance"] * frame["interest_rate"].fillna(0) / 12
    return frame
