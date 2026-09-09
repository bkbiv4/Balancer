from __future__ import annotations

import calendar
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from data import current_balance, forecast, upcoming
from db import adopt_recurring_candidate, create_bill_rule, create_debt_account, debt, events, generate_bill_instances, initialize, recurring_candidates, update_bill_status

st.set_page_config(page_title="Balance Command Center", page_icon="◈", layout="wide")
st.markdown("""<style>
.stApp { background: #0a1020; color: #eaf0ff; }
[data-testid="stMetric"] { background: #121d35; border: 1px solid #243657; padding: 15px; border-radius: 14px; }
h1,h2,h3 { color:#f4f7ff; }.calendar-day { min-height:125px;padding:9px;border:1px solid #243657;border-radius:10px;background:#121d35; }.empty{opacity:.4}.calendar-date{color:#a9bad7;font-size:.83rem}.calendar-entry{font-size:.78rem;margin-top:5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.income,.Paid{color:#67e8b6}.Pending{color:#ffd166}.Upcoming{color:#a9bad7}.Skipped{color:#ff9a9a}
</style>""", unsafe_allow_html=True)

DATABASE = Path("balance_command_center.db")
DEFAULT_WORKBOOK = Path("/Users/bbeuzard/Downloads/Balance Prediction.xlsx")

def money(value: float) -> str:
    return f"${value:,.0f}"

@st.cache_data(show_spinner=False)
def load_events() -> pd.DataFrame:
    return events(DATABASE)

@st.cache_data(show_spinner=False)
def load_debt() -> pd.DataFrame:
    return debt(DATABASE)

@st.cache_data(show_spinner=False)
def load_candidates() -> pd.DataFrame:
    return recurring_candidates(DATABASE)

def refresh() -> None:
    load_events.clear(); load_debt.clear(); load_candidates.clear(); st.rerun()

def render_calendar(frame: pd.DataFrame, year: int, month: int) -> None:
    grouped = {day: rows for day, rows in frame[(frame.date.dt.year == year) & (frame.date.dt.month == month)].groupby(frame.date.dt.date)}
    for week in calendar.Calendar(firstweekday=6).monthdatescalendar(year, month):
        cols = st.columns(7)
        for day, col in zip(week, cols):
            with col:
                items = grouped.get(day, pd.DataFrame())
                html = f'<div class="calendar-day {"" if day.month == month else "empty"}"><div class="calendar-date">{day.day}</div>'
                for _, item in items.head(3).iterrows():
                    kind = "income" if item.amount >= 0 else item.status
                    html += f'<div class="calendar-entry {kind}">{"+" if item.amount >= 0 else "−"}{money(abs(item.amount))} · {item["name"]}</div>'
                if len(items) > 3: html += f'<div class="calendar-entry">+{len(items)-3} more</div>'
                st.markdown(html + "</div>", unsafe_allow_html=True)

with st.sidebar:
    st.header("Balance Command Center")
    as_of = pd.Timestamp(st.date_input("As of", value=pd.Timestamp.today().date()))
    horizon = st.slider("Forecast days", 30, 365, 90, 30)
    st.caption("Data is saved locally in balance_command_center.db.")

imported = initialize(DATABASE, DEFAULT_WORKBOOK)
generate_bill_instances(DATABASE, as_of.date())
if imported: st.toast("Excel history and debt data imported into the local database.")
frame, debt_frame = load_events(), load_debt()
forecast_df, future = forecast(frame, as_of, horizon), upcoming(frame, as_of, 30)
balance = current_balance(frame, as_of)

st.title("Balance Command Center")
st.caption("Your cash flow, bills, and debt in one place.")
dashboard_tab, calendar_tab, bills_tab, debt_tab, transactions_tab = st.tabs(["Dashboard", "Calendar", "Bills", "Debt payoff", "Transactions"])

with dashboard_tab:
    low = float(forecast_df.projected_balance.min())
    bills = future[future.amount < 0]
    next_paycheck = future[future.amount > 0].head(1)
    cols = st.columns(4)
    cols[0].metric("Actual paid balance", money(balance))
    cols[1].metric(f"Lowest forecast in {horizon} days", money(low), money(low - balance))
    cols[2].metric("Bills in next 30 days", money(abs(bills.amount.sum())))
    cols[3].metric("Total revolving debt", money(debt_frame.balance.sum()))
    if not next_paycheck.empty:
        row = next_paycheck.iloc[0]; st.info(f"Next expected income: **{money(row.amount)}** on **{row.date:%b %-d}**.")
    chart = px.area(forecast_df, x="date", y="projected_balance", template="plotly_dark", color_discrete_sequence=["#7c9cff"])
    chart.update_layout(height=360, margin=dict(l=0,r=0,t=10,b=0), yaxis_title=None, xaxis_title=None)
    st.plotly_chart(chart, width="stretch")
    view = future[["date","name","amount","status"]].copy(); view["date"] = view.date.dt.strftime("%a, %b %-d"); view["amount"] = view.amount.map(money)
    st.subheader("Upcoming payments"); st.dataframe(view, hide_index=True, width="stretch", height=260)

with calendar_tab:
    st.subheader("Cash-flow calendar")
    options = sorted({(day.year,day.month) for day in frame.date})
    default = (as_of.year,as_of.month); idx = options.index(default) if default in options else len(options)-1
    selected = st.selectbox("Month", options, index=idx, format_func=lambda x: f"{calendar.month_name[x[1]]} {x[0]}")
    render_calendar(frame, *selected)
    st.caption("Green is paid. Amber is pending. Gray is upcoming.")

with bills_tab:
    st.subheader("Bills")
    st.caption("Add a recurring bill once. Each month's bill can then be marked upcoming, pending, paid, or skipped.")
    candidates = load_candidates()
    if not candidates.empty:
        with st.expander(f"Suggested recurring bills ({len(candidates)})", expanded=True):
            st.caption("These are inferred from regularly repeating imported transactions. Adding one replaces its future imported copies, so the forecast does not double-count it.")
            for _, candidate in candidates.head(12).iterrows():
                left, middle, right = st.columns([4, 3, 2])
                left.write(f"**{candidate['name']}**")
                middle.write(f"{money(candidate['monthly_amount'])} around day {candidate['due_day']} · seen {candidate['months_seen']} months")
                if right.button("Use as bill", key=f"candidate-{candidate['name']}"):
                    adopt_recurring_candidate(DATABASE, candidate["name"], float(candidate["monthly_amount"]), int(candidate["due_day"]))
                    generate_bill_instances(DATABASE, as_of.date())
                    refresh()
    with st.form("add_bill", clear_on_submit=True):
        left,middle,right = st.columns(3); name = left.text_input("Bill name", placeholder="Rent"); amount = middle.number_input("Monthly amount", min_value=0.01, value=100.00, step=5.00); due_day = right.number_input("Due day", 1, 31, 1); autopay = st.checkbox("Autopay")
        submitted = st.form_submit_button("Add recurring bill")
        if submitted:
            if name.strip():
                create_bill_rule(DATABASE, name, amount, due_day, autopay); generate_bill_instances(DATABASE, as_of.date()); refresh()
            else: st.error("Enter a bill name.")
    bill_events = future[future.record_type == "bill"].copy()
    if bill_events.empty: st.info("No recurring bills yet. Add one above to begin.")
    for _, bill in bill_events.iterrows():
        label = f"{bill.date:%b %-d} · {bill['name']} · {money(abs(bill.amount))} · {bill.status}"
        with st.expander(label):
            st.caption("Update this individual bill occurrence. Future months remain unchanged.")
            with st.form(f"bill_detail-{bill.id}"):
                left, right = st.columns(2)
                options = ["Upcoming", "Pending", "Paid", "Skipped"]
                status = left.selectbox("Payment status", options, index=options.index(bill.status))
                actual = right.number_input("Actual amount", min_value=0.0, value=float(abs(bill.amount)), step=1.0)
                if st.form_submit_button("Save bill update"):
                    update_bill_status(DATABASE, int(bill.id), status, -actual)
                    refresh()

with debt_tab:
    summary_section, cards_section, loans_section = st.tabs(["Debt summary", "Credit cards", "Loans"])
    with summary_section:
        st.subheader("Debt snapshot")
        chart = px.bar(debt_frame.sort_values("balance"), x="balance", y="name", orientation="h", color="utilization", color_continuous_scale=["#5b9dff","#ffd166","#ff6b6b"], template="plotly_dark")
        chart.update_layout(height=430, margin=dict(l=0,r=0,t=10,b=0), xaxis_title="Balance", yaxis_title=None); st.plotly_chart(chart, width="stretch")
        st.metric("Estimated monthly interest at current balances", money(debt_frame.monthly_interest.sum()))
        st.dataframe(debt_frame[["name","debt_type","balance","minimum_payment","monthly_interest"]], hide_index=True, width="stretch")
    with cards_section:
        st.subheader("Credit cards")
        cards = debt(DATABASE, "Credit Card")
        st.metric("Card balances", money(cards.balance.sum()))
        display = cards[["name","balance","credit_limit","utilization","interest_rate","minimum_payment","due_day"]].copy()
        display["utilization"] = display.utilization.fillna(0).map(lambda x: f"{x:.1%}")
        display["interest_rate"] = display.interest_rate.fillna(0).map(lambda x: f"{x:.1%}")
        st.dataframe(display, hide_index=True, width="stretch")
        with st.form("add_card", clear_on_submit=True):
            name = st.text_input("Card name")
            a,b,c,d = st.columns(4); balance = a.number_input("Current balance", min_value=0.0); limit = b.number_input("Credit limit", min_value=0.0); rate = c.number_input("APR %", min_value=0.0, max_value=100.0); minimum = d.number_input("Minimum payment", min_value=0.0)
            due = st.number_input("Due day", 1, 31, 1)
            if st.form_submit_button("Add credit card"):
                if name.strip(): create_debt_account(DATABASE, name, "Credit Card", balance, rate / 100, minimum, due, limit); refresh()
                else: st.error("Enter a card name.")
    with loans_section:
        st.subheader("Loans")
        loans = debt(DATABASE, "Loan")
        st.metric("Loan balances", money(loans.balance.sum()))
        if loans.empty: st.info("No loans added yet.")
        else: st.dataframe(loans[["name","balance","interest_rate","minimum_payment","due_day","monthly_interest"]], hide_index=True, width="stretch")
        with st.form("add_loan", clear_on_submit=True):
            name = st.text_input("Loan name")
            a,b,c = st.columns(3); balance = a.number_input("Remaining balance", min_value=0.0); rate = b.number_input("Interest rate %", min_value=0.0, max_value=100.0); payment = c.number_input("Monthly payment", min_value=0.0)
            due = st.number_input("Payment due day", 1, 31, 1)
            if st.form_submit_button("Add loan"):
                if name.strip(): create_debt_account(DATABASE, name, "Loan", balance, rate / 100, payment, due); refresh()
                else: st.error("Enter a loan name.")

with transactions_tab:
    st.subheader("Transaction ledger")
    statuses = st.multiselect("Status", ["Upcoming","Pending","Paid","Skipped"], default=["Upcoming","Pending","Paid"]); search = st.text_input("Search payee or transaction")
    ledger = frame[frame.status.isin(statuses)].copy()
    if search: ledger = ledger[ledger.name.str.contains(search, case=False, na=False)]
    ledger = ledger.sort_values("date", ascending=False)[["date","name","amount","status","source"]]; ledger["date"] = ledger.date.dt.strftime("%Y-%m-%d"); ledger["amount"] = ledger.amount.map(money)
    st.dataframe(ledger, hide_index=True, width="stretch", height=550)
