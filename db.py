from __future__ import annotations

import sqlite3
import shutil
from decimal import Decimal, ROUND_HALF_UP
from datetime import date
from math import isfinite
from pathlib import Path
from types import EllipsisType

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
    active INTEGER NOT NULL DEFAULT 1, end_date TEXT, start_date TEXT
);
CREATE TABLE IF NOT EXISTS bill_instances (
    id INTEGER PRIMARY KEY, bill_rule_id INTEGER NOT NULL REFERENCES bill_rules(id),
    due_date TEXT NOT NULL, name TEXT NOT NULL, amount REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('Upcoming','Pending','Paid','Skipped')) DEFAULT 'Upcoming',
    paid_date TEXT, actual_amount REAL,
    UNIQUE(bill_rule_id, due_date)
);
CREATE TABLE IF NOT EXISTS bill_amount_changes (
    bill_rule_id INTEGER NOT NULL REFERENCES bill_rules(id),
    effective_date TEXT NOT NULL, amount REAL NOT NULL,
    PRIMARY KEY(bill_rule_id, effective_date)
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
CREATE TABLE IF NOT EXISTS income_rules (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, amount REAL NOT NULL,
    start_date TEXT NOT NULL, frequency TEXT NOT NULL,
    end_date TEXT, active INTEGER NOT NULL DEFAULT 1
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
        if "start_date" not in bill_columns:
            connection.execute("ALTER TABLE bill_rules ADD COLUMN start_date TEXT")
        if "account_id" not in bill_columns:
            connection.execute("ALTER TABLE bill_rules ADD COLUMN account_id INTEGER REFERENCES accounts(id)")
        instance_columns = {row[1] for row in connection.execute("PRAGMA table_info(bill_instances)")}
        if "applied_principal" not in instance_columns:
            connection.execute("ALTER TABLE bill_instances ADD COLUMN applied_principal REAL NOT NULL DEFAULT 0")
        if "account_id" not in instance_columns:
            connection.execute("ALTER TABLE bill_instances ADD COLUMN account_id INTEGER REFERENCES accounts(id)")
        transaction_columns = {row[1] for row in connection.execute("PRAGMA table_info(transactions)")}
        if "category" not in transaction_columns:
            connection.execute("ALTER TABLE transactions ADD COLUMN category TEXT NOT NULL DEFAULT 'Uncategorized'")
        if "income_rule_id" not in transaction_columns:
            connection.execute("ALTER TABLE transactions ADD COLUMN income_rule_id INTEGER REFERENCES income_rules(id)")
        if "account_id" not in transaction_columns:
            connection.execute("ALTER TABLE transactions ADD COLUMN account_id INTEGER REFERENCES accounts(id)")
        connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS income_occurrence ON transactions(income_rule_id,date)")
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


def create_income(path: str | Path, name: str, amount: float, income_date: date, received: bool, frequency: str | None = None, end_date: date | None = None) -> None:
    if not name.strip() or amount <= 0:
        raise ValueError("Enter an income name and a positive amount.")
    if frequency not in (None, "Weekly", "Every two weeks", "Monthly"):
        raise ValueError("Unsupported income frequency.")
    if end_date and end_date < income_date:
        raise ValueError("The final income date must be on or after the first date.")
    with connect(path) as connection:
        rule_id = None
        if frequency:
            rule_id = connection.execute(
                "INSERT INTO income_rules(name,amount,start_date,frequency,end_date) VALUES (?,?,?,?,?)",
                (name.strip(), amount, income_date.isoformat(), frequency, end_date.isoformat() if end_date else None),
            ).lastrowid
        connection.execute(
            "INSERT INTO transactions(date,name,amount,status,paid_date,source,category,income_rule_id) VALUES (?,?,?,?,?,?,?,?)",
            (income_date.isoformat(), name.strip(), amount, "Paid" if received else "Upcoming", income_date.isoformat() if received else None, "recurring income" if frequency else "manual income", "Income", rule_id),
        )


def recent_net_pay_average(path: str | Path, as_of: date) -> float | None:
    with connect(path) as connection:
        rows = connection.execute(
            "SELECT net FROM paychecks WHERE pay_date<=? ORDER BY pay_date DESC,id DESC LIMIT 6",
            (as_of.isoformat(),),
        ).fetchall()
    if len(rows) < 6:
        return None
    average = sum(Decimal(str(row["net"])) for row in rows) / 6
    return float(average.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def apply_oracle_paycheck_average(path: str | Path, as_of: date) -> tuple[float, int]:
    amount = recent_net_pay_average(path, as_of)
    if amount is None or amount <= 0:
        raise ValueError("Import at least six paychecks dated on or before As of with a positive average net pay.")
    with connect(path) as connection:
        connection.execute(
            "UPDATE income_rules SET amount=? WHERE lower(trim(name))='oracle income' AND active=1",
            (amount,),
        )
        updated = connection.execute(
            "UPDATE transactions SET amount=? WHERE lower(trim(name))='oracle income' "
            "AND category='Income' AND amount>0 AND status='Upcoming' AND date>=?",
            (amount, as_of.isoformat()),
        ).rowcount
    return amount, updated


def generate_income_instances(path: str | Path, through: date) -> None:
    with connect(path) as connection:
        for rule in connection.execute("SELECT * FROM income_rules WHERE active=1").fetchall():
            anchor = pd.Timestamp(rule["start_date"])
            limit = min(through, date.fromisoformat(rule["end_date"])) if rule["end_date"] else through
            offset = 0
            while True:
                occurrence = (anchor + (pd.DateOffset(months=offset) if rule["frequency"] == "Monthly" else pd.Timedelta(days=offset * (7 if rule["frequency"] == "Weekly" else 14)))).date()
                if occurrence > limit:
                    break
                connection.execute(
                    "INSERT OR IGNORE INTO transactions(date,name,amount,status,source,category,income_rule_id) VALUES (?,?,?,'Upcoming','recurring income','Income',?)",
                    (occurrence.isoformat(), rule["name"], rule["amount"], rule["id"]),
                )
                offset += 1


def create_bill_rule(path: str | Path, name: str, amount: float, due_day: int, autopay: bool, end_date: date | None = None, *, account_id: int | None = None) -> None:
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO bill_rules(name,amount,due_day,autopay,end_date,account_id) VALUES (?,?,?,?,?,?)",
            (name.strip(), amount, due_day, int(autopay), end_date.isoformat() if end_date else None, account_id),
        )


def loan_payment_dates(start: date, due_day: int, *, end_date: date | None = None, occurrences: int | None = None) -> list[date]:
    """Resolve a finite monthly schedule, including a payment due on start."""
    if not 1 <= due_day <= 31:
        raise ValueError("Payment due day must be between 1 and 31.")
    if (end_date is None) == (occurrences is None):
        raise ValueError("Choose a final payment date or a number of occurrences.")
    if occurrences is not None and (isinstance(occurrences, bool) or not isinstance(occurrences, int) or occurrences < 1):
        raise ValueError("Number of occurrences must be a positive whole number.")
    month = pd.Timestamp(start).replace(day=1)
    dates = []
    while True:
        due = month.replace(day=min(due_day, calendar_month_end(month))).date()
        if end_date is not None and due > end_date:
            break
        if due >= start:
            dates.append(due)
            if occurrences is not None and len(dates) == occurrences:
                break
        month += pd.DateOffset(months=1)
    if not dates:
        raise ValueError("Final payment date must be on or after the next payment due date.")
    return dates


def create_loan(path: str | Path, name: str, balance: float, interest_rate: float, payment: float,
                due_day: int, start: date, *, end_date: date | None = None, occurrences: int | None = None,
                account_id: int | None = None) -> None:
    """Save the loan and its complete finite schedule together."""
    dates = loan_payment_dates(start, due_day, end_date=end_date, occurrences=occurrences)
    if not name.strip():
        raise ValueError("Enter a loan name.")
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO debt_accounts(name,balance,interest_rate,minimum_payment,due_day,debt_type) VALUES (?,?,?,?,?,'Loan')",
            (name.strip(), balance, interest_rate, payment, str(due_day)),
        )
        rule = connection.execute(
            "INSERT INTO bill_rules(name,amount,due_day,start_date,end_date,account_id) VALUES (?,?,?,?,?,?)",
            (name.strip(), payment, due_day, dates[0].isoformat(), dates[-1].isoformat(), account_id),
        )
        connection.executemany(
            "INSERT INTO bill_instances(bill_rule_id,due_date,name,amount,account_id) VALUES (?,?,?,?,?)",
            [(rule.lastrowid, day.isoformat(), name.strip(), -abs(payment), account_id) for day in dates],
        )


def adopt_recurring_candidate(path: str | Path, name: str, amount: float, due_day: int, end_date: date | None = None, *, account_id: int | None = None) -> None:
    """Create a rule and retire future imported copies to prevent forecast duplicates."""
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO bill_rules(name,amount,due_day,autopay,end_date,account_id) VALUES (?,?,?,0,?,?)",
            (name.strip(), amount, due_day, end_date.isoformat() if end_date else None, account_id),
        )
        connection.execute(
            "UPDATE transactions SET status='Skipped', source='replaced by bill rule' WHERE lower(name)=lower(?) AND date>=? AND status!='Paid'",
            (name.strip(), date.today().replace(day=1).isoformat()),
        )


def create_debt_account(
    path: str | Path, name: str, debt_type: str, balance: float, interest_rate: float,
    minimum_payment: float, due_day: int, credit_limit: float | None = None, *, account_id: int | None = None,
) -> None:
    """Create a debt account and, for cards, its minimum-payment bill rule."""
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO debt_accounts(name,balance,credit_limit,interest_rate,minimum_payment,due_day,debt_type) VALUES (?,?,?,?,?,?,?)",
            (name.strip(), balance, credit_limit, interest_rate, minimum_payment, str(due_day), debt_type),
        )
        if debt_type == "Credit Card":
            connection.execute(
                "INSERT INTO bill_rules(name,amount,due_day,autopay,account_id) VALUES (?,?,?,0,?)",
                (name.strip(), minimum_payment, due_day, account_id),
            )


def accounts(path: str | Path) -> pd.DataFrame:
    return dataframe(path, """
        WITH paid_movements AS (
            SELECT account_id, amount FROM transactions
            WHERE status='Paid' AND account_id IS NOT NULL
            UNION ALL
            SELECT account_id, COALESCE(actual_amount, amount) FROM bill_instances
            WHERE status='Paid' AND account_id IS NOT NULL
        ), totals AS (
            SELECT account_id, SUM(amount) AS amount FROM paid_movements GROUP BY account_id
        )
        SELECT a.id, a.name, a.account_type, a.current_balance AS starting_balance,
               ROUND(a.current_balance + COALESCE(t.amount, 0), 2) AS current_balance
        FROM accounts AS a LEFT JOIN totals AS t ON a.id=t.account_id
        ORDER BY a.account_type, a.name
    """)


def create_account(path: str | Path, name: str, account_type: str, current_balance: float) -> None:
    with connect(path) as connection:
        connection.execute("INSERT INTO accounts(name,account_type,current_balance) VALUES (?,?,?)", (name.strip(), account_type, current_balance))


def update_transaction_category(path: str | Path, transaction_id: int, category: str) -> None:
    with connect(path) as connection:
        connection.execute("UPDATE transactions SET category=? WHERE id=?", (category, transaction_id))


def create_transaction(
    path: str | Path, transaction_date: date, name: str, amount: float,
    status: str, category: str, account_id: int,
) -> None:
    if not name.strip():
        raise ValueError("Enter a transaction name.")
    if not isfinite(amount) or round(amount, 2) == 0:
        raise ValueError("Enter a nonzero amount in dollars and cents.")
    if account_id is None:
        raise ValueError("Select an account.")
    day = transaction_date.isoformat()
    with connect(path) as connection:
        connection.execute(
            "INSERT INTO transactions(date,name,amount,status,paid_date,category,account_id) VALUES (?,?,?,?,?,?,?)",
            (day, name.strip(), round(amount, 2), status, day if status == "Paid" else None, category, account_id),
        )


def update_transaction_details(
    path: str | Path, transaction_id: int, status: str, category: str, account_id: int | None,
) -> None:
    with connect(path) as connection:
        connection.execute(
            """UPDATE transactions
               SET status=?, category=?, account_id=?,
                   paid_date=CASE WHEN ?='Paid' THEN COALESCE(paid_date, ?) END
               WHERE id=?""",
            (status, category, account_id, status, date.today().isoformat(), transaction_id),
        )


def update_card(path: str | Path, card_id: int, balance: float, credit_limit: float, rate: float, minimum: float, due_day: int, priority: int, statement_balance: float | None, statement_date: date | None, promo_apr_end: date | None, notes: str, active: bool) -> None:
    with connect(path) as connection:
        connection.execute(
            "UPDATE debt_accounts SET balance=?,credit_limit=?,interest_rate=?,minimum_payment=?,due_day=?,extra_priority=?,statement_balance=?,statement_date=?,promo_apr_end=?,notes=?,active=? WHERE id=?",
            (balance,credit_limit,rate,minimum,str(due_day),priority,statement_balance,statement_date.isoformat() if statement_date else None,promo_apr_end.isoformat() if promo_apr_end else None,notes,int(active),card_id),
        )


def record_card_payment(path: str | Path, card_id: int, amount: float, *, account_id: int | None = None) -> None:
    with connect(path) as connection:
        card = connection.execute("SELECT * FROM debt_accounts WHERE id=?", (card_id,)).fetchone()
        if not card:
            return
        connection.execute("UPDATE debt_accounts SET balance=MAX(0,balance-?) WHERE id=?", (amount, card_id))
        day = date.today().isoformat()
        connection.execute(
            "INSERT INTO transactions(date,name,amount,status,paid_date,source,category,account_id) VALUES (?,?,?,?,?,?,?,?)",
            (day, f"{card['name']} payment", -amount, "Paid", day, "card payment", "Debt", account_id),
        )


def remove_credit_card(path: str | Path, card_id: int, *, archive: bool = True, cutoff: date | None = None) -> None:
    """Stop future card payments while retaining historical and paid records."""
    cutoff_date = (cutoff or date.today()).isoformat()
    with connect(path) as connection:
        card = connection.execute("SELECT * FROM debt_accounts WHERE id=? AND debt_type='Credit Card'", (card_id,)).fetchone()
        if not card:
            return
        connection.execute(
            "DELETE FROM bill_instances WHERE bill_rule_id IN (SELECT id FROM bill_rules WHERE lower(name)=lower(?)) AND due_date>? AND status!='Paid'",
            (card["name"], cutoff_date),
        )
        connection.execute(
            "UPDATE bill_rules SET active=0,end_date=CASE WHEN end_date IS NULL OR end_date>? THEN ? ELSE end_date END WHERE lower(name)=lower(?)",
            (cutoff_date, cutoff_date, card["name"]),
        )
        connection.execute(
            "DELETE FROM transactions WHERE (lower(name)=lower(?) OR lower(name)=lower(?)) AND date>? AND status!='Paid'",
            (card["name"], f"{card['name']} payment", cutoff_date),
        )
        if archive:
            connection.execute("UPDATE debt_accounts SET active=0 WHERE id=?", (card_id,))
        else:
            connection.execute("DELETE FROM debt_accounts WHERE id=?", (card_id,))


def rules(path: str | Path) -> pd.DataFrame:
    return dataframe(path, "SELECT * FROM bill_rules ORDER BY active DESC, name")


def update_bill_rule(
    path: str | Path, rule_id: int, amount: float, due_day: int, end_date: date | None,
    active: bool, *, account_id: int | None | EllipsisType = ...,
) -> None:
    end = end_date.isoformat() if end_date else None
    with connect(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        rule = connection.execute("SELECT * FROM bill_rules WHERE id=?", (rule_id,)).fetchone()
        if rule is None:
            return
        schedule = (amount, due_day, end, int(active))
        if schedule != (rule["amount"], rule["due_day"], rule["end_date"], rule["active"]):
            connection.execute("UPDATE bill_rules SET amount=?, due_day=?, end_date=?, active=? WHERE id=?", (*schedule, rule_id))
            connection.execute("DELETE FROM bill_instances WHERE bill_rule_id=? AND due_date>=? AND status='Upcoming'", (rule_id, date.today().replace(day=1).isoformat()))
        if account_id is not ... and account_id != rule["account_id"]:
            connection.execute("UPDATE bill_rules SET account_id=? WHERE id=?", (account_id, rule_id))
            connection.execute(
                """UPDATE bill_instances SET account_id=?
                   WHERE bill_rule_id=? AND status IN ('Upcoming','Pending') AND account_id IS ?""",
                (account_id, rule_id, rule["account_id"]),
            )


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
                if rule["start_date"] and due_date < rule["start_date"]:
                    continue
                if rule["end_date"] and due_date > rule["end_date"]:
                    continue
                change = connection.execute(
                    "SELECT amount FROM bill_amount_changes WHERE bill_rule_id=? AND effective_date<=? ORDER BY effective_date DESC LIMIT 1",
                    (rule["id"], due_date),
                ).fetchone()
                amount = change["amount"] if change else rule["amount"]
                connection.execute(
                    "INSERT OR IGNORE INTO bill_instances(bill_rule_id,due_date,name,amount,status,account_id) VALUES (?,?,?,?,?,?)",
                    (rule["id"], due_date, rule["name"], -abs(amount), "Upcoming", rule["account_id"]),
                )


def calendar_month_end(month: pd.Timestamp) -> int:
    return int((month + pd.offsets.MonthEnd(0)).day)


def update_bill_status(
    path: str | Path, instance_id: int, status: str, actual_amount: float | None = None,
    apply_to_remaining: bool = False, *, account_id: int | None | EllipsisType = ...,
) -> None:
    paid_date = date.today().isoformat() if status == "Paid" else None
    if actual_amount is not None:
        actual_amount = -abs(actual_amount)
    with connect(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        instance = connection.execute("SELECT * FROM bill_instances WHERE id=?", (instance_id,)).fetchone()
        if not instance:
            return
        if apply_to_remaining and actual_amount is not None:
            connection.execute(
                "INSERT INTO bill_amount_changes(bill_rule_id,effective_date,amount) VALUES (?,?,?) ON CONFLICT(bill_rule_id,effective_date) DO UPDATE SET amount=excluded.amount",
                (instance["bill_rule_id"], instance["due_date"], abs(actual_amount)),
            )
            remaining = connection.execute(
                "SELECT id,due_date FROM bill_instances WHERE bill_rule_id=? AND due_date>=? AND status IN ('Upcoming','Pending')",
                (instance["bill_rule_id"], instance["due_date"]),
            ).fetchall()
            for occurrence in remaining:
                change = connection.execute(
                    "SELECT amount FROM bill_amount_changes WHERE bill_rule_id=? AND effective_date<=? ORDER BY effective_date DESC LIMIT 1",
                    (instance["bill_rule_id"], occurrence["due_date"]),
                ).fetchone()
                connection.execute("UPDATE bill_instances SET amount=?,actual_amount=NULL WHERE id=?", (-abs(change["amount"]), occurrence["id"]))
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
            "UPDATE bill_instances SET status=?, paid_date=?, actual_amount=COALESCE(?, actual_amount), account_id=? WHERE id=?",
            (status, paid_date, actual_amount, instance["account_id"] if account_id is ... else account_id, instance_id),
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
    transactions = dataframe(path, """
        SELECT t.id, t.date, t.name, t.amount, t.status, t.paid_date, t.source, t.category,
               'transaction' AS record_type, t.account_id, a.name AS account
        FROM transactions AS t LEFT JOIN accounts AS a ON a.id=t.account_id
        UNION ALL
        SELECT b.id, b.due_date, b.name, COALESCE(b.actual_amount,b.amount), b.status, b.paid_date,
               'bill rule', 'Bills', 'bill', b.account_id, a.name
        FROM bill_instances AS b LEFT JOIN accounts AS a ON a.id=b.account_id
    """)
    return transactions.sort_values("date")


def debt(path: str | Path, debt_type: str | None = None, include_archived: bool = False) -> pd.DataFrame:
    query, params = "SELECT * FROM debt_accounts WHERE 1=1" if include_archived else "SELECT * FROM debt_accounts WHERE active=1", ()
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
