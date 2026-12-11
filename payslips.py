from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from typing import BinaryIO

def _amount(value: str) -> float:
    return float(value.replace(",", ""))


def parse_payslip_archive(path: str | Path | BinaryIO) -> list[tuple]:
    from pypdf import PdfReader

    rows = []
    summary = re.compile(r"Summary.*?Current\s+([\d,.]+)\s+([\d,.]+)\s+([\d,.]+)\s+([\d,.]+)\s+([\d,.]+)\s+Year to", re.S)
    with zipfile.ZipFile(path) as archive:
        for content in archive.namelist():
            if not content.lower().endswith(".pdf"):
                continue
            text = PdfReader(io.BytesIO(archive.read(content))).pages[0].extract_text() or ""
            payment_line = re.search(r"Payroll Period Payment Date\s+([^\n]+)", text)
            payment_dates = re.findall(r"\d{1,2}-[A-Za-z]{3}-\d{4}", payment_line.group(1)) if payment_line else []
            values = summary.search(text)
            retirement = re.search(r"ORCL 401K\s+([\d,]+\.\d{2})", text)
            if not payment_dates or not values or not retirement:
                continue
            gross, total_pretax, taxes, posttax, net = map(_amount, values.groups())
            retirement_401k = _amount(retirement.group(1))
            pay_date = __import__("datetime").datetime.strptime(payment_dates[-1], "%d-%b-%Y").date().isoformat()
            rows.append((pay_date, gross, net, taxes, retirement_401k, max(0, total_pretax - retirement_401k), posttax, Path(content).name))
    return rows
