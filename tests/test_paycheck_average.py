import tempfile
import unittest
from datetime import date
from pathlib import Path

from db import (initialize, connect, import_paychecks, create_income,
                recent_net_pay_average, apply_oracle_paycheck_average,
                generate_income_instances)


class PaycheckAverageTests(unittest.TestCase):
    def test_average_updates_only_upcoming_oracle_income(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'test.db'
            initialize(path)
            cutoff = date(2026, 12, 10)
            self.assertIsNone(recent_net_pay_average(path, cutoff))
            with self.assertRaises(ValueError):
                apply_oracle_paycheck_average(path, cutoff)
            import_paychecks(path, [
                (f'2026-{month:02d}-01', 3000, net, 0, 0, 0, 0, f'{month}.pdf')
                for month, net in enumerate([9999, 1000, 1100, 1200, 1300, 1400, 1500], 1)
            ] + [('2027-01-01', 9000, 9000, 0, 0, 0, 0, 'future.pdf')])
            self.assertEqual(recent_net_pay_average(path, cutoff), 1250)
            create_income(path, 'Oracle Income', 100, cutoff, False, 'Every two weeks')
            create_income(path, 'Other income', 200, cutoff, False)
            for status in ['Paid', 'Skipped', 'Pending']:
                with connect(path) as connection:
                    connection.execute("INSERT INTO transactions(date,name,amount,status,category) VALUES (?,'Oracle Income',300,?,'Income')", (cutoff.isoformat(), status))
            create_income(path, 'Oracle Income', 400, date(2026, 12, 1), False)
            amount, count = apply_oracle_paycheck_average(path, cutoff)
            self.assertEqual((amount, count), (1250, 1))
            generate_income_instances(path, date(2027, 1, 10))
            with connect(path) as connection:
                self.assertEqual(connection.execute("SELECT amount FROM income_rules").fetchone()[0], 1250)
                rows = connection.execute("SELECT amount FROM transactions WHERE income_rule_id IS NOT NULL").fetchall()
                self.assertTrue(all(row[0] == 1250 for row in rows))
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM transactions WHERE amount=300").fetchone()[0], 3)
                self.assertEqual(connection.execute("SELECT amount FROM transactions WHERE name='Other income'").fetchone()[0], 200)
                self.assertEqual(connection.execute("SELECT amount FROM transactions WHERE date='2026-12-01'").fetchone()[0], 400)


if __name__ == '__main__':
    unittest.main()
