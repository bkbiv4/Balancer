from __future__ import annotations

from pathlib import Path
import pandas as pd


TRANSACTION_COLUMNS = ["date", "name", "amount", "balance", "paid"]
DEBT_COLUMNS = ["name", "balance", "limit", "interest_rate", "minimum_payment", "due_day"]


def _clean_text(series: pd.Series) -> pd.Series:
    return series.fillna("").astype(str).str.replace("\xa0", " ", regex=False).str.strip()


def load_workbook_data(path: str | Path) -> dict[str, pd.DataFrame]:
    """Load the useful sections of the existing Balance Prediction workbook."""
    path = Path(path)
    transactions_raw = pd.read_excel(path, sheet_name="Balance Predictions", header=7, usecols="B:F")
    transactions_raw.columns = TRANSACTION_COLUMNS
    transactions = transactions_raw.copy()
    transactions["date"] = pd.to_datetime(transactions["date"], errors="coerce")
    transactions["amount"] = pd.to_numeric(transactions["amount"], errors="coerce")
    transactions = transactions.dropna(subset=["date", "amount"]).sort_values("date")
    transactions["name"] = _clean_text(transactions["name"])
    transactions["paid"] = _clean_text(transactions["paid"]).replace({"": "Planned"})
    transactions["type"] = transactions["amount"].ge(0).map({True: "Income", False: "Expense"})

    budget_raw = pd.read_excel(path, sheet_name="Budget", header=18, usecols="B:L")
    budget_raw.columns = [
        "name", "balance", "limit", "amount_to_percent", "utilization", "interest_rate",
        "minimum_payment", "due_day", "share_of_balance", "payment", "monthly_interest",
    ]
    debt = budget_raw.loc[:, ["name", "balance", "limit", "interest_rate", "minimum_payment", "due_day"]].copy()
    debt["balance"] = pd.to_numeric(debt["balance"], errors="coerce")
    debt["limit"] = pd.to_numeric(debt["limit"], errors="coerce")
    debt["interest_rate"] = pd.to_numeric(debt["interest_rate"], errors="coerce")
    debt["minimum_payment"] = pd.to_numeric(debt["minimum_payment"], errors="coerce")
    debt = debt.dropna(subset=["name", "balance"]).query("name != 'Total'")
    debt["name"] = _clean_text(debt["name"])
    debt["utilization"] = (debt["balance"] / debt["limit"]).where(debt["limit"] > 0)
    debt["monthly_interest"] = debt["balance"] * debt["interest_rate"].fillna(0) / 12

    paychecks_raw = pd.read_excel(path, sheet_name="Paycheck Breakdowns", header=2, usecols="B:H")
    paychecks_raw.columns = ["date", "gross", "pre_tax", "retirement", "taxes", "after_tax", "net_pay"]
    paychecks = paychecks_raw.copy()
    paychecks["date"] = pd.to_datetime(paychecks["date"], errors="coerce")
    for column in paychecks.columns[1:]:
        paychecks[column] = pd.to_numeric(paychecks[column], errors="coerce")
    paychecks = paychecks.dropna(subset=["date", "gross"])

    return {"transactions": transactions, "debt": debt, "paychecks": paychecks}


def current_balance(transactions: pd.DataFrame, as_of: pd.Timestamp) -> float:
    completed = transactions[(transactions["date"] <= as_of) & (transactions["status"] == "Paid")]
    return float(completed["amount"].sum())


def forecast(transactions: pd.DataFrame, as_of: pd.Timestamp, days: int = 90) -> pd.DataFrame:
    start = pd.Timestamp(as_of).normalize()
    end = start + pd.Timedelta(days=days)
    baseline = current_balance(transactions, start)
    future = transactions[(transactions["date"] > start) & (transactions["date"] <= end) & (transactions["status"] != "Skipped")].copy()
    dates = pd.DataFrame({"date": pd.date_range(start, end, freq="D")})
    daily = future.groupby("date", as_index=False)["amount"].sum()
    view = dates.merge(daily, on="date", how="left").fillna({"amount": 0})
    view["projected_balance"] = baseline + view["amount"].cumsum()
    return view


def upcoming(transactions: pd.DataFrame, as_of: pd.Timestamp, days: int = 30) -> pd.DataFrame:
    end = pd.Timestamp(as_of).normalize() + pd.Timedelta(days=days)
    return transactions[(transactions["date"] >= as_of.normalize()) & (transactions["date"] <= end) & (transactions["status"] != "Skipped")].sort_values("date").copy()
