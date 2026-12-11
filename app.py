from __future__ import annotations

import calendar
import io
import re
import zipfile
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st
from pypdf.errors import PyPdfError

from data import current_balance, forecast, upcoming
from db import accounts, adopt_recurring_candidate, backup_database, create_account, create_bill_rule, create_debt_account, create_income, create_loan, debt, delete_event, events, generate_bill_instances, generate_income_instances, import_paychecks, initialize, loan_payment_dates, loan_payment_summary, paychecks, record_card_payment, remove_credit_card, recurring_candidates, retire_duplicate_imported_bill_copies, rules, update_bill_rule, update_bill_status, update_card
from payslips import parse_payslip_archive
from db import apply_oracle_paycheck_average, recent_net_pay_average, connect, create_transaction, update_transaction_details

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
div[class*="st-key-bill-row-"] { padding:6px 0; border-bottom:1px solid #243047; }
</style>""", unsafe_allow_html=True)

DATABASE = Path("balance_command_center.db")
DEFAULT_WORKBOOK = Path("/Users/bbeuzard/Downloads/Balance Prediction.xlsx")
TRANSACTION_CATEGORIES = ["Uncategorized", "Income", "Housing", "Utilities", "Debt", "Insurance", "Food", "Shopping", "Subscriptions", "Entertainment", "Savings"]


def account_selector(container, account_id: int | None = None, *, allow_unassigned: bool = False, key: str | None = None) -> int | None:
    labels = {int(row.id): row.name for row in load_accounts().itertuples()}
    if allow_unassigned:
        labels = {None: "Unassigned", **labels}
    options = list(labels)
    return container.selectbox(
        "Account", options, index=options.index(account_id) if account_id in labels else None,
        format_func=labels.__getitem__, placeholder="Select an account", key=key,
    )

def money(value: float) -> str:
    return f"{'−' if value < 0 else ''}${abs(value):,.2f}"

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


def default_payment_account() -> int | None:
    account_frame = load_accounts()
    sofi = account_frame.loc[account_frame.name.str.strip().str.casefold() == "sofi", "id"]
    return int(sofi.iloc[0]) if not sofi.empty else None

@st.cache_data(show_spinner=False)
def load_paychecks() -> pd.DataFrame:
    return paychecks(DATABASE)

@st.cache_data(show_spinner=False)
def load_candidates() -> pd.DataFrame:
    return recurring_candidates(DATABASE)

def refresh() -> None:
    load_events.clear(); load_debt.clear(); load_accounts.clear(); load_paychecks.clear(); load_candidates.clear(); st.rerun()

def render_bill_rule_editor(selected_rule, key_prefix: str) -> None:
    a, b = st.columns(2)
    rule_amount = a.number_input("Monthly amount ($)", min_value=0.01, value=float(selected_rule.amount), format="%.2f", key=f"{key_prefix}-amount")
    rule_day = b.number_input("Payment due day", 1, 31, int(selected_rule.due_day), key=f"{key_prefix}-day")
    active = st.checkbox("Active", value=bool(selected_rule.active), key=f"{key_prefix}-active")
    has_end = st.checkbox("Has a final payment date", value=pd.notna(selected_rule.end_date), key=f"{key_prefix}-has-end")
    end = st.date_input("Final payment date", value=pd.Timestamp(selected_rule.end_date).date() if pd.notna(selected_rule.end_date) else as_of.date(), key=f"{key_prefix}-end") if has_end else None
    assigned_account = int(selected_rule.account_id) if pd.notna(selected_rule.account_id) else None
    account_id = account_selector(st, assigned_account, allow_unassigned=True, key=f"{key_prefix}-account")
    st.caption("Changes the recurring schedule and regenerates upcoming bills. Paid occurrences are preserved.")
    if st.button("Save recurring schedule", key=f"{key_prefix}-save"):
        update_bill_rule(DATABASE, int(selected_rule.id), rule_amount, rule_day, end, active, account_id=account_id)
        generate_bill_instances(DATABASE, as_of.date())
        refresh()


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
        assigned_account = int(item.account_id) if pd.notna(item.account_id) else None
        account_id = account_selector(st, assigned_account, allow_unassigned=True)
        if item.record_type == "bill":
            actual = st.number_input("Bill amount", min_value=0.0, value=float(abs(item.amount)), step=1.0)
            apply_to_remaining = st.checkbox("Apply amount to this and remaining bills in the series")
            st.caption("Updates unpaid bills from this date onward and future generated bills. Earlier bills and other paid or skipped bills keep their amounts. Status changes apply only to this bill.")
        else:
            categories = TRANSACTION_CATEGORIES
            category = st.selectbox("Category", categories, index=categories.index(item.category) if item.category in categories else 0)
        save = st.form_submit_button("Save changes", type="primary")
        if save:
            if item.record_type == "bill":
                update_bill_status(DATABASE, int(item.id), status, -actual, apply_to_remaining, account_id=account_id)
            else:
                update_transaction_details(DATABASE, int(item.id), status, category, account_id)
            st.session_state.pop("selected_calendar_event", None)
            refresh()
    if record_type == "bill":
        with connect(DATABASE) as connection:
            linked_rule = connection.execute("SELECT bill_rule_id FROM bill_instances WHERE id=?", (event_id,)).fetchone()
        if linked_rule:
            rule_frame = rules(DATABASE)
            selected_rule = rule_frame[rule_frame.id == linked_rule[0]]
            if not selected_rule.empty:
                with st.expander("Edit recurring schedule"):
                    render_bill_rule_editor(selected_rule.iloc[0], f"detail-rule-{linked_rule[0]}")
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
    debt_accounts = debt(DATABASE, include_archived=True)
    payment_groups = {
        row.name.strip().casefold(): "Loans" if row.debt_type == "Loan" else "Credit card payments"
        for row in debt_accounts.itertuples()
    }
    def payment_group_for(name):
        return payment_groups.get(name.strip().casefold(), "Bills")

    candidates = load_candidates()
    if not candidates.empty:
        with st.expander(f"Suggested recurring bills ({len(candidates)})"):
            st.caption("These are inferred from regularly repeating imported transactions. Adding one replaces its future imported copies, so the forecast does not double-count it.")
            for _, candidate in candidates.head(12).iterrows():
                left, middle, right = st.columns([4, 3, 2])
                left.write(f"**{candidate['name']}**")
                middle.write(f"{money(candidate['monthly_amount'])} around day {candidate['due_day']} · seen {candidate['months_seen']} months")
                if right.button("Use as bill", key=f"candidate-{candidate['name']}"):
                    adopt_recurring_candidate(DATABASE, candidate["name"], float(candidate["monthly_amount"]), int(candidate["due_day"]), candidate["last_seen"].date(), account_id=default_payment_account())
                    generate_bill_instances(DATABASE, as_of.date())
                    refresh()
    with st.expander("＋ Add bill"):
        left,middle,right = st.columns(3); name = left.text_input("Bill name", placeholder="Rent"); amount = middle.number_input("Monthly amount", min_value=0.01, value=100.00, step=5.00); due_day = right.number_input("Due day", 1, 31, 1); autopay = st.checkbox("Autopay")
        bill_account_id = account_selector(st, default_payment_account(), allow_unassigned=True, key="new-bill-account")
        has_end_date = st.checkbox("This bill ends after a final payment")
        end_date = st.date_input("Final payment date") if has_end_date else None
        submitted = st.button("Add recurring bill")
        if submitted:
            if name.strip():
                create_bill_rule(DATABASE, name, amount, due_day, autopay, end_date, account_id=bill_account_id)
                generate_bill_instances(DATABASE, as_of.date())
                refresh()
            else: st.error("Enter a bill name.")
    bill_events = frame[frame.record_type == "bill"].copy()
    month_options = sorted(set(bill_events.date.dt.to_period("M").astype(str)) | {str(as_of.to_period("M"))})
    controls = st.columns([2, 1, 1])
    selected_month = controls[0].selectbox("Month", month_options, index=month_options.index(str(as_of.to_period("M"))), format_func=lambda month: pd.Timestamp(month).strftime("%B %Y"), key="bills-month")
    show_paid = controls[1].checkbox("Show paid", key="bills-show-paid")
    show_skipped = controls[2].checkbox("Show skipped", key="bills-show-skipped")
    month_bills = bill_events[bill_events.date.dt.to_period("M").astype(str) == selected_month].copy()
    unpaid = month_bills[month_bills.status.isin(["Upcoming", "Pending"])].sort_values("date")
    paid = month_bills[month_bills.status == "Paid"]
    totals = st.columns(3)
    totals[0].metric("Remaining due", money(unpaid.amount.abs().sum()))
    totals[1].metric("Paid this month", money(paid.amount.abs().sum()))
    next_payment = unpaid[unpaid.date >= as_of]
    totals[2].metric("Next payment", money(abs(next_payment.iloc[0].amount)) if not next_payment.empty else "—")
    if not next_payment.empty:
        totals[2].caption(f"{next_payment.iloc[0]['name']} · {next_payment.iloc[0].date:%b %d}")
    st.caption("Totals include all payment sections for the selected month. Overdue means unpaid and due before As of.")
    visible = month_bills[month_bills.status.isin(["Upcoming", "Pending"] + (["Paid"] if show_paid else []) + (["Skipped"] if show_skipped else []))].copy()
    visible["paid_order"] = visible.status.map({"Upcoming": 0, "Pending": 0, "Paid": 1, "Skipped": 2})
    visible = visible.sort_values(["paid_order", "date", "name"])
    for payment_group in ["Bills", "Loans", "Credit card payments"]:
        st.subheader(payment_group)
        group_payments = visible[visible.name.map(payment_group_for) == payment_group]
        if group_payments.empty:
            st.info("No payments match this view. Try another month or use Show paid or Show skipped to see completed items.")
        else:
            header = st.columns([1, 3, 1.3, 1.3, 2.4])
            for column, title in zip(header, ["Due", "Payee", "Amount", "Status", "Actions"]):
                column.caption(title)
            for bill in group_payments.itertuples():
                with st.container(key=f"bill-row-{bill.id}"):
                    due_col, name_col, amount_col, status_col, actions = st.columns([1, 3, 1.3, 1.3, 2.4], vertical_alignment="center")
                    due_col.write(f"{bill.date:%b %d}")
                    name_col.write(bill.name)
                    if pd.notna(bill.account):
                        name_col.caption(bill.account)
                    amount_col.markdown(f'<div style="text-align:right;font-variant-numeric:tabular-nums">{money(abs(bill.amount))}</div>', unsafe_allow_html=True)
                    status = "Overdue" if bill.status in ("Upcoming", "Pending") and bill.date < as_of else bill.status
                    color = {"Paid": "green", "Upcoming": "blue", "Pending": "orange", "Overdue": "red", "Skipped": "gray"}[status]
                    status_col.markdown(f":{color}-background[{status}]")
                    with actions:
                        pay_action, detail_action = st.columns(2)
                        if bill.status in ("Upcoming", "Pending"):
                            if pay_action.button("Mark paid", key=f"bill-pay-{bill.id}", width="stretch"):
                                update_bill_status(DATABASE, int(bill.id), "Paid", float(bill.amount))
                                refresh()
                        if detail_action.button("Details", key=f"bill-details-{bill.id}", width="stretch"):
                            show_event_modal(int(bill.id), "bill")

    with st.expander("Manage recurring schedules"):
        rule_frame = rules(DATABASE)
        if rule_frame.empty:
            st.info("No recurring schedules yet.")
        else:
            selected_rule_id = st.selectbox("Recurring schedule", rule_frame.id.tolist(), format_func=lambda rule_id: rule_frame.loc[rule_frame.id == rule_id, "name"].iloc[0])
            selected_rule = rule_frame[rule_frame.id == selected_rule_id].iloc[0]
            render_bill_rule_editor(selected_rule, f"manage-rule-{selected_rule_id}")

with income_tab:
    st.subheader("Income")
    st.caption("Add take-home pay or other income. Received income affects your paid balance; upcoming income appears in your forecast.")
    with st.container(border=True):
        st.markdown("**Oracle income estimate**")
        oracle_average = recent_net_pay_average(DATABASE, as_of.date())
        if oracle_average is None:
            st.caption("Import at least six paychecks dated on or before As of in the Paychecks tab to calculate an average.")
        else:
            st.metric("Average net pay · last 6 paychecks", money(oracle_average))
        st.caption("Applies to upcoming Oracle Income on or after As of and its active recurring rule. Received payments stay unchanged. Apply again after importing new paychecks to refresh the estimate.")
        if message := st.session_state.pop("oracle_average_message", None):
            st.success(message)
        if st.button("Use 6-paycheck average for Oracle Income", disabled=oracle_average is None or oracle_average <= 0):
            amount, updated = apply_oracle_paycheck_average(DATABASE, as_of.date())
            st.session_state["oracle_average_message"] = f"Oracle Income set to {money(amount)}. Updated {updated} upcoming payment(s) and the active recurring amount."
            refresh()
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
    st.caption("Import a ZIP containing Oracle payslip PDFs to view paycheck history and totals. This does not add income to your forecast; use the Income tab for that.")
    paycheck_archive = st.file_uploader("Payslip ZIP archive", type=["zip"], key="paycheck_archive")
    if message := st.session_state.pop("paycheck_import_message", None):
        st.success(message)
    if st.button("Import paychecks", disabled=paycheck_archive is None):
        try:
            paycheck_rows = parse_payslip_archive(io.BytesIO(paycheck_archive.getvalue()))
        except (zipfile.BadZipFile, PyPdfError, ValueError, IndexError, RuntimeError, NotImplementedError):
            st.error("Could not read this archive. Upload a valid ZIP containing readable, unencrypted Oracle payslip PDFs.")
        else:
            if not paycheck_rows:
                st.warning("No supported payslips found. Use Oracle payslip PDFs with a payment date, Current summary, and ORCL 401K entry.")
            else:
                imported_count = import_paychecks(DATABASE, paycheck_rows)
                skipped_count = len(paycheck_rows) - imported_count
                st.session_state["paycheck_import_message"] = f"Imported {imported_count} paycheck(s). Skipped {skipped_count} already-imported file(s)."
                refresh()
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
        st.dataframe(
            account_frame[["name", "account_type", "starting_balance", "current_balance"]],
            hide_index=True, width="stretch",
            column_config={
                "name": "Account",
                "account_type": "Type",
                "starting_balance": st.column_config.NumberColumn("Starting balance", format="$%.2f"),
                "current_balance": st.column_config.NumberColumn("Current balance", format="$%.2f"),
            },
        )
    with st.form("add_account", clear_on_submit=True):
        a,b,c = st.columns(3); name = a.text_input("Account name"); kind = b.selectbox("Type", ["Checking", "Savings", "Cash", "Investment"]); account_balance = c.number_input("Starting balance", value=0.0, help="Enter the balance before the paid transactions and bills you plan to link to this account.")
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
        amount_col, account_col = st.columns(2)
        payment_amount = amount_col.number_input("Payment amount", min_value=0.01, value=1.0 if pd.isna(card.minimum_payment) or card.minimum_payment <= 0 else float(card.minimum_payment), key="record_payment")
        payment_account_id = account_selector(account_col, default_payment_account(), allow_unassigned=True, key=f"card-payment-account-{card.id}")
        if st.button("Record card payment"):
            record_card_payment(DATABASE, int(card.id), payment_amount, account_id=payment_account_id)
            refresh()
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
                create_debt_account(DATABASE, name, "Credit Card", balance, rate / 100, minimum, due, limit, account_id=default_payment_account())
                generate_bill_instances(DATABASE, as_of.date())
                refresh()
            else: st.error("Enter a card name.")

with loans_tab:
    st.subheader("Loans")
    loans = loan_payment_summary(DATABASE)
    st.metric("Estimated remaining scheduled payments", money(loans.balance.sum()))
    st.caption("These estimates come from future scheduled transactions. Replace them with actual payoff balances when you have statements.")
    if loans.empty: st.info("No loans added yet.")
    else:
        loan_display = loans[["name","balance","payments_remaining","interest_rate","minimum_payment","due_day","monthly_interest"]]
        st.dataframe(loan_display.style.format({
            "balance": "${:,.2f}",
            "interest_rate": "{:.3%}",
            "minimum_payment": "${:,.2f}",
            "monthly_interest": "${:,.2f}",
        }, na_rep="—"), hide_index=True, width="stretch")
    # New widget identities also reset the browser's displayed values after saving.
    loan_form_version = st.session_state.get("loan_form_version", 0)
    loan_key_prefix = f"loan_form_{loan_form_version}"
    with st.container(border=True):
        name = st.text_input("Loan name", key=f"{loan_key_prefix}_name")
        a,b,c = st.columns(3); balance = a.number_input("Remaining balance", min_value=0.0, key=f"{loan_key_prefix}_balance"); rate = b.number_input("Interest rate %", min_value=0.0, max_value=100.0, key=f"{loan_key_prefix}_rate"); payment = c.number_input("Recurring monthly payment", min_value=0.01, key=f"{loan_key_prefix}_payment")
        due = st.number_input("Payment due day", 1, 31, 1, key=f"{loan_key_prefix}_due")
        loan_end_mode = st.radio("Loan payment schedule", ["Final payment date", "Number of occurrences"], horizontal=True, key=f"{loan_key_prefix}_end_mode")
        loan_end_date = None
        loan_occurrences = None
        if loan_end_mode == "Final payment date":
            next_payment = loan_payment_dates(as_of.date(), due, occurrences=1)[0]
            loan_end_date = st.date_input("Final loan payment date", value=next_payment, min_value=next_payment, key=f"{loan_key_prefix}_end_date")
        else:
            loan_occurrences = st.number_input("Number of remaining payments", min_value=1, value=12, step=1, key=f"{loan_key_prefix}_occurrences")
        schedule = loan_payment_dates(as_of.date(), due, end_date=loan_end_date, occurrences=loan_occurrences)
        st.caption(f"{len(schedule)} monthly payment(s), starting {schedule[0]:%b %d, %Y} and ending {schedule[-1]:%b %d, %Y}. Counts start with the next due date on or after As of.")
        if st.button("Add loan", key=f"{loan_key_prefix}_submit"):
            if name.strip():
                create_loan(DATABASE, name, balance, rate / 100, payment, due, as_of.date(),
                            end_date=loan_end_date, occurrences=loan_occurrences, account_id=default_payment_account())
                st.session_state["loan_form_version"] = loan_form_version + 1
                refresh()
            else: st.error("Enter a loan name.")

with transactions_tab:
    st.subheader("Transaction ledger")
    with st.expander("Add transaction"):
        if load_accounts().empty:
            st.info("Add an account in the Accounts tab first.")
        else:
            with st.form("add_transaction", clear_on_submit=True):
                left, right = st.columns(2)
                transaction_name = left.text_input("Transaction name")
                transaction_date = right.date_input("Date", as_of.date())
                account_id = account_selector(left)
                transaction_amount = right.number_input(
                    "Amount ($)", value=0.0, step=0.01, format="%.2f",
                    help="Enter a negative amount for an expense or a positive amount for income.",
                )
                transaction_status = left.selectbox("Status", ["Paid", "Pending", "Upcoming"])
                transaction_category = right.selectbox("Category", TRANSACTION_CATEGORIES)
                if st.form_submit_button("Add transaction", type="primary"):
                    try:
                        create_transaction(
                            DATABASE, transaction_date, transaction_name, transaction_amount,
                            transaction_status, transaction_category, account_id,
                        )
                    except ValueError as error:
                        st.error(str(error))
                    else:
                        refresh()
    statuses = st.multiselect("Status", ["Upcoming","Pending","Paid","Skipped"], default=["Upcoming","Pending","Paid"]); search = st.text_input("Search payee or transaction")
    ledger = frame[frame.status.isin(statuses)].copy()
    if search:
        ledger = ledger[ledger.name.str.contains(search, case=False, na=False, regex=False)]
    ledger = ledger.sort_values("date", ascending=False)
    rows = ledger[["date", "name", "amount", "status", "account", "source"]].copy()
    rows["date"] = rows.date.dt.strftime("%Y-%m-%d")
    rows["amount"] = rows.amount.map(money)
    selection = st.dataframe(
        rows, hide_index=True, width="stretch", height=550, key="transaction_ledger",
        on_select="rerun", selection_mode="single-row",
    ).selection.rows
    has_selection = bool(selection and selection[0] < len(ledger))
    if st.button("Open selected transaction", disabled=not has_selection):
        selected = ledger.iloc[selection[0]]
        show_event_modal(int(selected.id), selected.record_type)
