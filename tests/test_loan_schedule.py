import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from db import connect, create_loan, generate_bill_instances, initialize, loan_payment_dates


class LoanScheduleTests(unittest.TestCase):
    def test_count_starts_with_next_due_date(self):
        self.assertEqual(loan_payment_dates(date(2026, 12, 8), 1, occurrences=3),
                         [date(2027, 1, 1), date(2027, 2, 1), date(2027, 3, 1)])
        self.assertEqual(loan_payment_dates(date(2026, 12, 8), 8, occurrences=1),
                         [date(2026, 12, 8)])

    def test_month_end_and_leap_year(self):
        self.assertEqual(loan_payment_dates(date(2028, 1, 31), 31, occurrences=3),
                         [date(2028, 1, 31), date(2028, 2, 29), date(2028, 3, 31)])

    def test_final_date_is_inclusive(self):
        self.assertEqual(loan_payment_dates(date(2026, 12, 8), 15, end_date=date(2027, 2, 15)),
                         [date(2026, 12, 15), date(2027, 1, 15), date(2027, 2, 15)])
        self.assertEqual(len(loan_payment_dates(date(2026, 12, 8), 15, end_date=date(2027, 2, 14))), 2)

    def test_invalid_schedule(self):
        for kwargs in ({}, {'occurrences': 0}, {'occurrences': 1.5},
                       {'end_date': date(2026, 12, 9)},
                       {'end_date': date(2027, 1, 15), 'occurrences': 2}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                loan_payment_dates(date(2026, 12, 8), 15, **kwargs)

    def test_saved_schedule_survives_regeneration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'test.db'
            initialize(path)
            create_loan(path, 'Loan', 2400, 0, 100, 1, date(2026, 12, 8), occurrences=24)
            generate_bill_instances(path, date(2026, 1, 1), months=60)
            generate_bill_instances(path, date(2027, 2, 1), months=60)
            with connect(path) as connection:
                dates = [row[0] for row in connection.execute('SELECT due_date FROM bill_instances ORDER BY due_date')]
            self.assertEqual(len(dates), 24)
            self.assertEqual((dates[0], dates[-1]), ('2027-01-01', '2028-12-01'))
            with self.assertRaises(sqlite3.IntegrityError):
                create_loan(path, 'Loan', 2400, 0, 100, 1, date(2026, 12, 8), occurrences=3)
            with connect(path) as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM bill_rules').fetchone()[0], 1)

    def test_existing_database_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'test.db'
            with sqlite3.connect(path) as connection:
                connection.execute("CREATE TABLE bill_rules (id INTEGER PRIMARY KEY, name TEXT, amount REAL, due_day INTEGER, frequency TEXT DEFAULT 'Monthly', autopay INTEGER DEFAULT 0, active INTEGER DEFAULT 1, end_date TEXT)")
                connection.execute("INSERT INTO bill_rules(name,amount,due_day) VALUES ('Existing',10,1)")
            initialize(path)
            initialize(path)
            generate_bill_instances(path, date(2026, 12, 8), months=2)
            with connect(path) as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM bill_instances').fetchone()[0], 2)


if __name__ == '__main__':
    unittest.main()
