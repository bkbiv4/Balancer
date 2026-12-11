# Balance Command Center

A local Streamlit dashboard for the existing `Balance Prediction.xlsx` workbook. On its first launch it imports the workbook transaction history and debt data into a local SQLite database named `balance_command_center.db`. The original workbook remains unchanged.

## Run it

1. In this folder, create and activate a Python virtual environment.
2. Install the packages: `pip install -r requirements.txt`
3. Start the dashboard: `streamlit run app.py`
4. Open the local address Streamlit displays. The dashboard automatically finds `/Users/bbeuzard/Downloads/Balance Prediction.xlsx` for its first import.

## Workbook sections used

- `Balance Predictions`: date, transaction name, amount, running balance, and paid status
- `Budget`: credit balances, limits, interest rates, and payments
- `Paycheck Breakdowns`: paycheck information for future expansion

The app saves bill rules, individual bill instances, and payment statuses in the local database. It does not save edits back to the workbook.

## Import paychecks

Open **Paychecks**, upload a ZIP containing Oracle payslip PDFs, and click **Import paychecks**. The importer recognizes payment dates, the Current summary, and ORCL 401K entries. Previously imported PDF filenames are skipped. Unsupported layouts are not imported. Paycheck history is separate from forecast income; add that in the **Income** tab.
