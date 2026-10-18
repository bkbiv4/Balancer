from __future__ import annotations

import calendar
import re
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from data import current_balance, forecast, upcoming
from db import accounts, adopt_recurring_candidate, backup_database, create_account, create_bill_rule, create_debt_account, create_income, debt, delete_event, events, generate_bill_instances, generate_income_instances, import_paychecks, initialize, loan_payment_summary, paychecks, record_card_payment, remove_credit_card, recurring_candidates, retire_duplicate_imported_bill_copies, rules, update_bill_rule, update_bill_status, update_card, update_transaction_category, update_transaction_status
from payslips import parse_payslip_archive

st.set_page_config(page_title="Balance Command Center", page_icon="◈", layout="wide")
st.markdown("""<style>
.stApp { background: #0a1020; color: #eaf0ff; }
[data-testid="stMetric"] { background: #121d35; border: 1px solid #243657; padding: 15px; border-radius: 14px; }
h1,h2,h3 { color:#f4f7ff; }.calendar-day { min-height:125px;padding:9px;border:1px solid #243657;border-radius:10px;background:#121d35; }.empty{opacity:.4}.calendar-date{color:#a9bad7;font-size:.83rem}.calendar-entry{font-size:.78rem;margin-top:5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.income,.Paid{color:#67e8b6}.Pending{color:#ffd166}.Upcoming{color:#a9bad7}.Skipped{color:#ff9a9a}
div[class*="st-key-calendar-event-income"] button, div[class*="st-key-calendar-event-Paid"] button { color:#67e8b6!important; border-color:#276c56!important; background:#112b27!important; }
div[class*="st-key-calendar-event-Pending"] button { color:#ffd166!important; border-color:#7a5b1e!important; background:#302711!important; }
div[class*="st-key-calendar-event-Upcoming"] button { color:#b7c9ea!important; border-color:#36527d!important; background:#15223a!important; }
div[class*="st-key-calendar-event-Skipped"] button { color:#ff9a9a!important; border-color:#70393d!important; background:#30181c!important; text-decoration:line-through; }
[data-testid="stSidebar"] { min-width:230px!important; max-width:230px!important; }
.block-container { padding-top:4rem; }
div[class*="st-key-calendar-day-"][data-testid="stVerticalBlock"] { min-height:148px; display:flex; flex-direction:column; }
div[class*="st-key-calendar-day-"] [data-testid="stVerticalBlock"] { gap:2px; }
div[class*="st-key-calendar-day-"] [data-testid="stElementContainer"]:has(.calendar-balance) { margin-top:auto; padding-top:4px; }
div[class*="st-key-calendar-day-"] button { min-height:22px; padding:2px 6px; font-size:.75rem; }
div[class*="st-key-calendar-day-"] button p { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
div[class*="st-key-calendar-event-"] button { height:42px; text-align:left; justify-content:flex-start; }
div[class*="st-key-calendar-event-"] button [data-testid="stMarkdownContainer"] { width:100%; min-width:0; }
div[class*="st-key-calendar-event-"] button p { margin:0; line-height:17px; }
div[class*="st-key-calendar-event-"] button p:last-child { overflow:visible; text-overflow:clip; font-variant-numeric:tabular-nums; }
div[class*="st-key-calendar-day-negative"] { background:#261620; border-radius:10px; }
div[class*="st-key-calendar-day-"][class*="current-"] { box-shadow:0 0 0 2px #6b96ff; border-radius:10px; }
.calendar-balance { font-size:.72rem; line-height:1.3; color:#a9bad7; }
.calendar-balance.negative { color:#ff9a9a; }
</style>""", unsafe_allow_html=True)

DATABASE = Path("balance_command_center.db")
DEFAULT_WORKBOOK = Path("/Users/bbeuzard/Downloads/Balance Prediction.xlsx")

def money(value: float) -> str:
    return f"{'−' if value < 0 else ''}${abs(value):,.0f}"

def day_number(value: object, default: int = 1) -> int:
    """Accept Excel labels such as '31st' as well as numeric due days."""
    match = re.search(r"\d+", str(value))
    return max(1, min(31, int(match.group()))) if match else default

@st.cache_data(show_spinner=False)
def load_events() -> pd.DataFrame:
    return events(DATABASE)

@st.cache_data(show_spinner=False)
def load_debt() -> pd.DataFrame:
    return debt(DATABASE)

@st.cache_data(show_spinner=False)
def load_accounts() -> pd.DataFrame:
    return accounts(DATABASE)

@st.cache_data(show_spinner=False)
def load_paychecks() -> pd.DataFrame:
    return paychecks(DATABASE)

@st.cache_data(show_spinner=False)
def load_candidates() -> pd.DataFrame:
    return recurring_candidates(DATABASE)

def refresh() -> None:
    load_events.clear(); load_debt.clear(); load_accounts.clear(); load_paychecks.clear(); load_candidates.clear(); st.rerun()

@st.dialog("Transaction details")
def show_event_modal(event_id: int, record_type: str) -> None:
    current = load_events()
    match = current[(current.id == event_id) & (current.record_type == record_type)]
    if match.empty:
        st.info("This transaction is no longer available.")
        if st.button("Close"):
            st.session_state.pop("selected_calendar_event", None)
            st.rerun()
        return
    item = match.iloc[0]
    st.subheader(item["name"])
    st.caption(f"{item.date:%A, %B} {item.date.day}, {item.date:%Y} · {item.source}")
    st.metric("Scheduled amount", money(item.amount))
    options = ["Upcoming", "Pending", "Paid", "Skipped"]
    with st.form("calendar_event_detail"):
        status = st.selectbox("Status", options, index=options.index(item.status))
        if item.record_type == "bill":
            actual = st.number_input("Bill amount", min_value=0.0, value=float(abs(item.amount)), step=1.0)
            apply_to_remaining = st.checkbox("Apply amount to this and remaining bills in the series")
            st.caption("Updates unpaid bills from this date onward and future generated bills. Earlier bills and other paid or skipped bills keep their amounts. Status changes apply only to this bill.")
        else:
            categories = ["Uncategorized", "Income", "Housing", "Utilities", "Debt", "Insurance", "Food", "Shopping", "Subscriptions", "Entertainment", "Savings"]
            category = st.selectbox("Category", categories, index=categories.index(item.category) if item.category in categories else 0)
        save = st.form_submit_button("Save changes", type="primary")
        if save:
            if item.record_type == "bill":
                update_bill_status(DATABASE, int(item.id), status, -actual, apply_to_remaining)
            else:
                update_transaction_status(DATABASE, int(item.id), status)
                update_transaction_category(DATABASE, int(item.id), category)
            st.session_state.pop("selected_calendar_event", None)
            refresh()
    if st.button("Close"):
        st.session_state.pop("selected_calendar_event", None)
        st.rerun()
    st.divider()
    st.caption("Delete removes only this transaction or bill occurrence. It cannot be undone from the app.")
    confirm_delete = st.checkbox("I want to permanently delete this item", key=f"confirm-delete-{record_type}-{event_id}")
    if st.button("Delete this item", type="secondary", disabled=not confirm_delete):
        delete_event(DATABASE, event_id, record_type)
        st.session_state.pop("selected_calendar_event", None)
        refresh()

def render_calendar(frame: pd.DataFrame, year: int, month: int, balance_frame: pd.DataFrame, as_of: pd.Timestamp) -> None:
    grouped = {day: rows for day, rows in frame[(frame.date.dt.year == year) & (frame.date.dt.month == month)].groupby(frame.date.dt.date)}
    month_days = [day for week in calendar.Calendar(firstweekday=6).monthdatescalendar(year, month) for day in week]
    balances = {}
    actual_balance = current_balance(balance_frame, as_of)
    for day in month_days:
        timestamp = pd.Timestamp(day)
        if timestamp <= as_of.normalize():
            balances[day] = float(balance_frame[(balance_frame.date <= timestamp) & (balance_frame.status == "Paid")].amount.sum())
        else:
            planned = balance_frame[(balance_frame.date > as_of.normalize()) & (balance_frame.date <= timestamp) & (balance_frame.status != "Skipped")]
            balances[day] = actual_balance + float(planned.amount.sum())
    for label, column in zip(["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"], st.columns(7)):
        column.markdown(f"<div style='color:#8da3c7;font-size:.8rem;font-weight:700;padding:0 8px 6px'>{label}</div>", unsafe_allow_html=True)
    for week in calendar.Calendar(firstweekday=6).monthdatescalendar(year, month):
        cols = st.columns(7)
        for day, col in zip(week, cols):
            with col:
                items = grouped.get(day, pd.DataFrame())
                day_key = f"calendar-day-{'negative-' if balances[day] < 0 and day.month == month else ''}{'current-' if day == pd.Timestamp.today().date() else ''}{day.isoformat()}"
                with st.container(border=True, height=180, key=day_key):
                    st.caption(f"{day.day} · Today" if day == pd.Timestamp.today().date() else str(day.day))
                    if day.month == month:
                        for _, item in items.head(2).iterrows():
                            marker = {"Paid": "✓", "Pending": "◷", "Upcoming": "○", "Skipped": "×"}[item.status]
                            key = f"calendar-{item.record_type}-{item.id}"
                            event_style = "income" if item.amount >= 0 else item.status
                            with st.container(key=f"calendar-event-{event_style}-{item.record_type}-{item.id}"):
                                if st.button(f"{marker} {item['name']}\n\n**{'+' if item.amount >= 0 else ''}${abs(item.amount):,.2f}**", key=key, width="stretch", help=f"{item['name']} · {item.status} · ${abs(item.amount):,.2f}"):
                                    st.session_state["selected_calendar_event"] = {"id": int(item.id), "record_type": item.record_type}
                        if len(items) > 2:
                            if st.button(f"+{len(items)-2} more", key=f"more-{day}"):
                                st.session_state.calendar_agenda_day = day
                                st.session_state.open_calendar_agenda = True
                                st.rerun()
                        st.markdown(f"<div class='calendar-balance {'negative' if balances[day] < 0 else ''}'>Projected balance: {money(balances[day])}</div>", unsafe_allow_html=True)

with st.sidebar:
    st.header("Balance Command Center")
    as_of = pd.Timestamp(st.date_input("As of", value=pd.Timestamp.today().date()))
    horizon = st.slider("Forecast days", 30, 365, 90, 30)
    with st.expander("Settings"):
        st.caption("Data is saved locally in balance_command_center.db.")

imported = initialize(DATABASE)
generate_income_instances(DATABASE, (as_of + pd.Timedelta(days=horizon)).date())
generate_bill_instances(DATABASE, as_of.date())
retire_duplicate_imported_bill_copies(DATABASE)
if imported: st.toast("Excel history and debt data imported into the local database.")
frame, debt_frame = load_events(), load_debt()
forecast_df, future = forecast(frame, as_of, horizon), upcoming(frame, as_of, 30)
balance = current_balance(frame, as_of)

st.title("Balance Command Center")
st.caption("Your cash flow, bills, and debt in one place.")
dashboard_tab, calendar_tab, bills_tab, income_tab, paychecks_tab, accounts_tab, debt_tab, cards_tab, loans_tab, transactions_tab = st.tabs(["Dashboard", "Calendar", "Bills", "Income", "Paychecks", "Accounts", "Debt summary", "Credit cards", "Loans", "Transactions"])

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
        row = next_paycheck.iloc[0]; st.info(f"Next expected income: **{money(row.amount)}** on **{row.date:%b} {row.date.day}**.")
    chart = px.area(forecast_df, x="date", y="projected_balance", template="plotly_dark", color_discrete_sequence=["#7c9cff"])
    chart.update_layout(height=360, margin=dict(l=0,r=0,t=10,b=0), yaxis_title=None, xaxis_title=None)
    st.plotly_chart(chart, width="stretch")
    view = future[["date","name","amount","status"]].copy(); view["date"] = view.date.dt.strftime("%a, %b ") + view.date.dt.day.astype(str); view["amount"] = view.amount.map(money)
    st.subheader("Upcoming payments"); st.dataframe(view, hide_index=True, width="stretch", height=260)
    overdue = frame[(frame.record_type == "bill") & (frame.date < as_of.normalize()) & (frame.status.isin(["Upcoming", "Pending"]))]
    due_soon = future[(future.amount < 0) & (future.date <= as_of.normalize() + pd.Timedelta(days=7))]
    if not overdue.empty:
        st.warning(f"{len(overdue)} bill(s) are overdue and still need a status update.")
    if not due_soon.empty:
        st.info(f"{len(due_soon)} payment(s) are due in the next 7 days: {money(abs(due_soon.amount.sum()))} total.")
    spending = frame[(frame.date.dt.to_period("M") == as_of.to_period("M")) & (frame.amount < 0) & (frame.status != "Skipped")].copy()
    if not spending.empty:
        st.subheader("This month's spending")
        spending["category"] = spending.category.fillna("Uncategorized")
        chart = px.pie(spending.groupby("category", as_index=False).amount.sum().assign(amount=lambda x: x.amount.abs()), names="category", values="amount", template="plotly_dark", hole=.45)
        chart.update_layout(height=300, margin=dict(l=0,r=0,t=10,b=0)); st.plotly_chart(chart, width="stretch")

with calendar_tab:
    st.subheader("Cash-flow calendar")
    calendar_frame = frame[frame.source != "replaced by bill rule"]
    if "calendar_month_date" not in st.session_state:
        st.session_state.calendar_month_date = as_of.replace(day=1).date()
    selected_date = pd.Timestamp(st.session_state.calendar_month_date)
    nav_left, nav_title, nav_right, nav_today, nav_view = st.columns([1,4,1,1,3])
    if nav_left.button("Previous", help="Previous month", width="stretch"):
        st.session_state.calendar_month_date = (selected_date - pd.DateOffset(months=1)).date()
        st.session_state.pop("calendar_agenda_day", None)
        st.rerun()
    nav_title.markdown(f"<h3 style='text-align:center;margin:0'>{selected_date:%B %Y}</h3>", unsafe_allow_html=True)
    if nav_right.button("Next", help="Next month", width="stretch"):
        st.session_state.calendar_month_date = (selected_date + pd.DateOffset(months=1)).date()
        st.session_state.pop("calendar_agenda_day", None)
        st.rerun()
    if nav_today.button("Today", width="stretch"):
        st.session_state.calendar_month_date = pd.Timestamp.today().replace(day=1).date()
        st.session_state.pop("calendar_agenda_day", None)
        st.rerun()
    if st.session_state.pop("open_calendar_agenda", False):
        st.session_state.calendar_view = "Agenda"
    calendar_view = nav_view.radio("Calendar view", ["Month", "Agenda"], horizontal=True, key="calendar_view", label_visibility="collapsed")
    selected = (selected_date.year, selected_date.month)
    event_filter = st.multiselect("Show", ["Bills", "Income", "Debt", "Pending"], default=["Bills", "Income", "Debt", "Pending"])
    filtered = calendar_frame.copy()
    if "Bills" not in event_filter: filtered = filtered[filtered.record_type != "bill"]
    if "Income" not in event_filter: filtered = filtered[filtered.amount <= 0]
    if "Pending" not in event_filter: filtered = filtered[filtered.status != "Pending"]
    if "Debt" not in event_filter: filtered = filtered[~filtered.name.str.contains("loan|affirm|sofi|klarna|paypal|blowout|tcg", case=False, na=False)]
    if calendar_view == "Month":
        render_calendar(filtered, *selected, calendar_frame, as_of)
    else:
        agenda = filtered[(filtered.date.dt.year == selected[0]) & (filtered.date.dt.month == selected[1])]
        agenda_day = st.session_state.get("calendar_agenda_day")
        if agenda_day:
            st.caption(f"Showing {agenda_day:%B %d, %Y}")
            if st.button("Show entire month"):
                st.session_state.pop("calendar_agenda_day", None)
                st.rerun()
            agenda = agenda[agenda.date.dt.date == agenda_day]
        if agenda.empty:
            st.info("No transactions for this period and selected filters.")
        for day, day_items in agenda.groupby(agenda.date.dt.date):
            st.markdown(f"**{day:%A, %B %d}**")
            for _, item in day_items.iterrows():
                if st.button(f"{item['name']} · ${abs(item.amount):,.2f} · {item.status}", key=f"agenda-{item.record_type}-{item.id}", width="stretch"):
                    st.session_state["selected_calendar_event"] = {"id": int(item.id), "record_type": item.record_type}
    st.caption("Paid: check mark / green. Pending: clock / amber. Upcoming: circle / blue. Skipped: cross. Green also indicates income.")
    selected_event = st.session_state.get("selected_calendar_event")
    if selected_event:
        show_event_modal(int(selected_event["id"]), selected_event["record_type"])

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
                    adopt_recurring_candidate(DATABASE, candidate["name"], float(candidate["monthly_amount"]), int(candidate["due_day"]), candidate["last_seen"].date())
                    generate_bill_instances(DATABASE, as_of.date())
                    refresh()
    with st.container(border=True):
        left,middle,right = st.columns(3); name = left.text_input("Bill name", placeholder="Rent"); amount = middle.number_input("Monthly amount", min_value=0.01, value=100.00, step=5.00); due_day = right.number_input("Due day", 1, 31, 1); autopay = st.checkbox("Autopay")
        has_end_date = st.checkbox("This bill ends after a final payment")
        end_date = st.date_input("Final payment date") if has_end_date else None
        submitted = st.button("Add recurring bill")
        if submitted:
            if name.strip():
                create_bill_rule(DATABASE, name, amount, due_day, autopay, end_date); generate_bill_instances(DATABASE, as_of.date()); refresh()
            else: st.error("Enter a bill name.")
    bill_events = future[future.record_type == "bill"].copy()
    if bill_events.empty: st.info("No recurring bills yet. Add one above to begin.")
    for _, bill in bill_events.iterrows():
        label = f"{bill.date:%b} {bill.date.day} · {bill['name']} · {money(abs(bill.amount))} · {bill.status}"
        with st.expander(label):
            st.caption("Update this bill, or apply its amount to the remaining unpaid bills in its series.")
            with st.form(f"bill_detail-{bill.id}"):
                left, right = st.columns(2)
                options = ["Upcoming", "Pending", "Paid", "Skipped"]
                status = left.selectbox("Payment status", options, index=options.index(bill.status))
                actual = right.number_input("Actual amount", min_value=0.0, value=float(abs(bill.amount)), step=1.0)
                apply_to_remaining = st.checkbox("Apply amount to this and remaining bills in the series")
                if st.form_submit_button("Save bill update"):
                    update_bill_status(DATABASE, int(bill.id), status, -actual, apply_to_remaining)
                    refresh()

    st.subheader("Edit recurring rules")
    rule_frame = rules(DATABASE)
    if rule_frame.empty:
        st.info("No recurring rules yet. Add a bill above to begin.")
    else:
        selected_rule_name = st.selectbox("Recurring rule", rule_frame.name.tolist())
        selected_rule = rule_frame[rule_frame.name == selected_rule_name].iloc[0]
        with st.container(border=True):
            a,b = st.columns(2); rule_amount = a.number_input("Rule monthly amount", min_value=0.01, value=float(selected_rule.amount)); rule_day = b.number_input("Rule due day", 1, 31, int(selected_rule.due_day))
            active = st.checkbox("Active", value=bool(selected_rule.active))
            has_rule_end = st.checkbox("Rule has an end date", value=pd.notna(selected_rule.end_date))
            rule_end = st.date_input("Rule final payment date", value=pd.Timestamp(selected_rule.end_date).date() if pd.notna(selected_rule.end_date) else as_of.date()) if has_rule_end else None
            if st.button("Save recurring rule"):
                update_bill_rule(DATABASE, int(selected_rule.id), rule_amount, rule_day, rule_end, active); generate_bill_instances(DATABASE, as_of.date()); refresh()

with income_tab:
    st.subheader("Income")
    st.caption("Add take-home pay or other income. Received income affects your paid balance; upcoming income appears in your forecast.")
    with st.container(border=True):
        income_name = st.text_input("Income name", placeholder="Paycheck", key="income_name")
        income_amount = st.number_input("Income amount", min_value=0.01, value=1000.0, step=50.0, key="income_amount")
        income_date = st.date_input("First income date", value=as_of.date(), key="income_date")
        income_status = st.selectbox("Income status", ["Upcoming", "Received"], key="income_status")
        income_frequency = st.selectbox("Repeat", ["One time", "Weekly", "Every two weeks", "Monthly"], key="income_frequency")
        income_end = None
        if income_frequency != "One time":
            st.caption("Only the first payment uses the selected status. Later payments start as upcoming. Monthly payments keep the original day, using the last day in shorter months.")
            if st.checkbox("Income has a final date", key="income_has_end"):
                income_end = st.date_input("Final income date", value=income_date, min_value=income_date, key="income_end")
        if st.button("Add income", type="primary"):
            try:
                create_income(DATABASE, income_name, income_amount, income_date, income_status == "Received", None if income_frequency == "One time" else income_frequency, income_end)
                generate_income_instances(DATABASE, (as_of + pd.Timedelta(days=horizon)).date())
            except ValueError as error:
                st.error(str(error))
            else:
                refresh()
    income_events = frame[(frame.amount > 0) & (frame.category == "Income")].copy()
    if income_events.empty:
        st.info("No income entries yet. Add one above to begin.")
    else:
        st.caption("Click an income entry to update its status in transaction details.")
        for _, item in income_events.sort_values("date", ascending=False).head(50).iterrows():
            if st.button(f"{item.date:%b %d, %Y} · {item['name']} · ${item.amount:,.2f} · {'Received' if item.status == 'Paid' else item.status}", key=f"income-event-{item.id}", width="stretch"):
                show_event_modal(int(item.id), "transaction")

with paychecks_tab:
    st.subheader("Paychecks")
    paycheck_frame = load_paychecks()
    if paycheck_frame.empty:
        st.info("No payslips imported yet.")
    else:
        paycheck_frame["pay_date"] = pd.to_datetime(paycheck_frame["pay_date"])
        years = sorted(paycheck_frame.pay_date.dt.year.unique(), reverse=True)
        selected_year = st.selectbox("Year", years)
        paycheck_frame = paycheck_frame[paycheck_frame.pay_date.dt.year == selected_year].copy()
        st.caption(f"{len(paycheck_frame)} imported paychecks")
        cols = st.columns(4)
        cols[0].metric("Latest gross", money(paycheck_frame.iloc[0].gross))
        cols[1].metric("Latest net", money(paycheck_frame.iloc[0].net))
        cols[2].metric("Latest taxes", money(paycheck_frame.iloc[0].taxes))
        cols[3].metric("Latest 401(k)", money(paycheck_frame.iloc[0].retirement_401k))
        st.subheader("Totals and averages")
        fields = ["gross", "net", "taxes", "retirement_401k", "pretax_other", "posttax_deductions"]
        summary = pd.DataFrame({"Total": paycheck_frame[fields].sum(), "Average per paycheck": paycheck_frame[fields].mean()})
        summary.index = ["Gross pay", "Net pay", "Taxes", "401(k)", "Other pretax", "Post-tax deductions"]
        summary = summary.map(money)
        st.dataframe(summary, width="stretch")
        view = paycheck_frame[["pay_date","gross","net","taxes","retirement_401k","pretax_other","posttax_deductions"]].copy()
        view.columns = ["Pay date","Gross","Net","Taxes","401(k)","Other pretax","Post-tax deductions"]
        st.dataframe(view, hide_index=True, width="stretch")
        chart = px.bar(paycheck_frame.sort_values("pay_date"), x="pay_date", y=["gross","net"], barmode="group", template="plotly_dark")
        chart.update_layout(height=320, margin=dict(l=0,r=0,t=10,b=0), yaxis_title=None, xaxis_title=None)
        st.plotly_chart(chart, width="stretch")

with accounts_tab:
    st.subheader("Accounts")
    account_frame = load_accounts()
    if account_frame.empty:
        st.info("Add checking, savings, or cash accounts to track their actual balances separately from the forecast.")
    else:
        st.dataframe(account_frame, hide_index=True, width="stretch")
    with st.form("add_account", clear_on_submit=True):
        a,b,c = st.columns(3); name = a.text_input("Account name"); kind = b.selectbox("Type", ["Checking", "Savings", "Cash", "Investment"]); account_balance = c.number_input("Current balance", value=0.0)
        if st.form_submit_button("Add account"):
            if name.strip(): create_account(DATABASE, name, kind, account_balance); refresh()
            else: st.error("Enter an account name.")
    st.download_button("Download database backup", data=DATABASE.read_bytes(), file_name=f"balance-command-center-{pd.Timestamp.now():%Y%m%d-%H%M}.db", mime="application/octet-stream")

with debt_tab:
    st.subheader("Debt snapshot")
    chart = px.bar(debt_frame.sort_values("balance"), x="balance", y="name", orientation="h", color="utilization", color_continuous_scale=["#5b9dff","#ffd166","#ff6b6b"], template="plotly_dark")
    chart.update_layout(height=430, margin=dict(l=0,r=0,t=10,b=0), xaxis_title="Balance", yaxis_title=None); st.plotly_chart(chart, width="stretch")
    st.metric("Estimated monthly interest at current balances", money(debt_frame.monthly_interest.sum()))
    st.dataframe(debt_frame[["name","debt_type","balance","minimum_payment","monthly_interest"]], hide_index=True, width="stretch")

with cards_tab:
    st.subheader("Credit cards")
    cards = debt(DATABASE, "Credit Card")
    st.metric("Card balances", money(cards.balance.sum()))
    display = cards[["name","balance","credit_limit","utilization","interest_rate","minimum_payment","due_day"]].copy()
    display["utilization"] = display.utilization.fillna(0).map(lambda x: f"{x:.1%}")
    display["interest_rate"] = display.interest_rate.fillna(0).map(lambda x: f"{x:.1%}")
    st.dataframe(display, hide_index=True, width="stretch")
    if not cards.empty:
        st.subheader("Manage a card")
        selected_name = st.selectbox("Credit card", cards.name.tolist())
        card = cards[cards.name == selected_name].iloc[0]
        monthly_rate = 0 if pd.isna(card.interest_rate) else float(card.interest_rate) / 12
        payment = 0 if pd.isna(card.minimum_payment) else float(card.minimum_payment)
        payoff_months = None if payment <= float(card.balance) * monthly_rate else (0 if card.balance == 0 else __import__('math').ceil(-__import__('math').log(1 - monthly_rate * card.balance / payment) / __import__('math').log(1 + monthly_rate)) if monthly_rate else __import__('math').ceil(card.balance / payment))
        left, middle, right = st.columns(3)
        left.metric("Utilization", f"{card.utilization:.1%}" if pd.notna(card.utilization) else "—")
        middle.metric("Estimated monthly interest", money(card.monthly_interest))
        right.metric("Payoff at current payment", f"{payoff_months} months" if payoff_months is not None else "Payment too low")
        with st.form("edit_card"):
            a,b,c,d = st.columns(4); balance = a.number_input("Current balance", min_value=0.0, value=float(card.balance)); limit = b.number_input("Credit limit", min_value=0.0, value=0.0 if pd.isna(card.credit_limit) else float(card.credit_limit)); rate = c.number_input("APR %", min_value=0.0, max_value=100.0, value=0.0 if pd.isna(card.interest_rate) else float(card.interest_rate) * 100); minimum = d.number_input("Minimum payment", min_value=0.0, value=0.0 if pd.isna(card.minimum_payment) else float(card.minimum_payment))
            a,b,c = st.columns(3); due = a.number_input("Due day", 1, 31, day_number(card.due_day)); priority = b.number_input("Extra-payment priority", 1, 99, int(card.extra_priority)); statement_balance = c.number_input("Statement balance", min_value=0.0, value=float(card.statement_balance or 0))
            statement_date = st.date_input("Statement closing date", value=pd.Timestamp(card.statement_date).date() if pd.notna(card.statement_date) else None)
            promo_date = st.date_input("Promo APR end", value=pd.Timestamp(card.promo_apr_end).date() if pd.notna(card.promo_apr_end) else None)
            notes = st.text_area("Notes", value=card.notes or "")
            active = st.checkbox("Card is active", value=bool(card.active))
            if st.form_submit_button("Save card details"):
                update_card(DATABASE, int(card.id), balance, limit, rate / 100, minimum, due, priority, statement_balance or None, statement_date, promo_date, notes, active); refresh()
        pay_a, pay_b = st.columns([2,5])
        payment_amount = pay_a.number_input("Payment amount", min_value=0.01, value=1.0 if pd.isna(card.minimum_payment) or card.minimum_payment <= 0 else float(card.minimum_payment), key="record_payment")
        if pay_b.button("Record card payment"):
            record_card_payment(DATABASE, int(card.id), payment_amount); refresh()
    all_cards = debt(DATABASE, "Credit Card", include_archived=True)
    if not all_cards.empty:
        with st.expander("Archive or delete a credit card"):
            removal_id = st.selectbox("Card to archive or delete", all_cards.id.tolist(), format_func=lambda value: next(f"{row['name']}" + (" (archived)" if not row.active else "") for _, row in all_cards.iterrows() if row.id == value))
            st.caption("Both actions stop recurring payments and remove future unpaid transactions after today. Today's transactions, older transactions, and paid records are preserved. Archive keeps the card details; delete removes them.")
            archive_col, delete_col = st.columns(2)
            if archive_col.button("Archive credit card"):
                remove_credit_card(DATABASE, int(removal_id), archive=True)
                refresh()
            if delete_col.button("Delete credit card"):
                remove_credit_card(DATABASE, int(removal_id), archive=False)
                refresh()
    st.caption("Adding a credit card also schedules a monthly bill for its minimum payment on its due day.")
    with st.form("add_card", clear_on_submit=True):
        name = st.text_input("Card name")
        a,b,c,d = st.columns(4); balance = a.number_input("Current balance", min_value=0.0); limit = b.number_input("Credit limit", min_value=0.0); rate = c.number_input("APR %", min_value=0.0, max_value=100.0); minimum = d.number_input("Minimum payment", min_value=0.0)
        due = st.number_input("Due day", 1, 31, 1)
        if st.form_submit_button("Add credit card"):
            if name.strip():
                create_debt_account(DATABASE, name, "Credit Card", balance, rate / 100, minimum, due, limit)
                generate_bill_instances(DATABASE, as_of.date())
                refresh()
            else: st.error("Enter a card name.")

with loans_tab:
    st.subheader("Loans")
    loans = loan_payment_summary(DATABASE)
    st.metric("Estimated remaining scheduled payments", money(loans.balance.sum()))
    st.caption("These estimates come from future scheduled transactions. Replace them with actual payoff balances when you have statements.")
    if loans.empty: st.info("No loans added yet.")
    else: st.dataframe(loans[["name","balance","payments_remaining","interest_rate","minimum_payment","due_day","monthly_interest"]], hide_index=True, width="stretch")
    with st.container(border=True):
        name = st.text_input("Loan name")
        a,b,c = st.columns(3); balance = a.number_input("Remaining balance", min_value=0.0); rate = b.number_input("Interest rate %", min_value=0.0, max_value=100.0); payment = c.number_input("Recurring monthly payment", min_value=0.01)
        due = st.number_input("Payment due day", 1, 31, 1)
        loan_has_end_date = st.checkbox("This loan has a final payment date")
        loan_end_date = st.date_input("Final loan payment date") if loan_has_end_date else None
        if st.button("Add loan"):
            if name.strip():
                create_debt_account(DATABASE, name, "Loan", balance, rate / 100, payment, due)
                create_bill_rule(DATABASE, name, payment, due, False, loan_end_date)
                generate_bill_instances(DATABASE, as_of.date())
                refresh()
            else: st.error("Enter a loan name.")

with transactions_tab:
    st.subheader("Transaction ledger")
    statuses = st.multiselect("Status", ["Upcoming","Pending","Paid","Skipped"], default=["Upcoming","Pending","Paid"]); search = st.text_input("Search payee or transaction")
    ledger = frame[frame.status.isin(statuses)].copy()
    if search: ledger = ledger[ledger.name.str.contains(search, case=False, na=False)]
    ledger = ledger.sort_values("date", ascending=False)[["date","name","amount","status","source"]]; ledger["date"] = ledger.date.dt.strftime("%Y-%m-%d"); ledger["amount"] = ledger.amount.map(money)
    st.dataframe(ledger, hide_index=True, width="stretch", height=550)
