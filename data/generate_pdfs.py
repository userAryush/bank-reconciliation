"""Generate deterministic PDF bank statements from the synthetic CSV data."""

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Flowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.pdfgen.canvas import Canvas


_REQUIRED_COLUMNS = (
    "Buchungstag",
    "Auftraggeber",
    "Verwendungszweck",
    "Betrag",
)
_BANK_NAME = "Beispielbank AG"
_IBAN = "DE00 0000 0000 0000 0000 00 (fiktiv)"


@dataclass(frozen=True)
class Transaction:
    """A CSV transaction with its untouched display strings."""

    booking_date: str
    payer: str
    purpose: str
    amount: str
    parsed_date: datetime


class NumberedCanvas(Canvas):
    """Canvas that adds a total page count after all pages are laid out."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["invariant"] = 1
        super().__init__(*args, **kwargs)
        self._saved_page_states: list[dict[str, object]] = []

    def showPage(self) -> None:
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        page_count = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_page_number(page_count)
            super().showPage()
        super().save()

    def _draw_page_number(self, page_count: int) -> None:
        self.saveState()
        self.setFont(_FONT_REGULAR, 8)
        self.drawRightString(
            A4[0] - 36,
            18,
            f"Seite {self._pageNumber} von {page_count}",
        )
        self.restoreState()


_FONT_REGULAR = "Helvetica"
_FONT_BOLD = "Helvetica-Bold"


def _register_fonts() -> None:
    """Use a Unicode TrueType font when a common system font is available."""
    global _FONT_REGULAR, _FONT_BOLD

    if "StatementSans" in pdfmetrics.getRegisteredFontNames():
        _FONT_REGULAR = "StatementSans"
        _FONT_BOLD = "StatementSans-Bold"
        return

    font_pairs = (
        (Path(r"C:\Windows\Fonts\arial.ttf"), Path(r"C:\Windows\Fonts\arialbd.ttf")),
        (
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ),
    )
    for regular_path, bold_path in font_pairs:
        if regular_path.is_file() and bold_path.is_file():
            pdfmetrics.registerFont(TTFont("StatementSans", str(regular_path)))
            pdfmetrics.registerFont(TTFont("StatementSans-Bold", str(bold_path)))
            _FONT_REGULAR = "StatementSans"
            _FONT_BOLD = "StatementSans-Bold"
            return


def _read_transactions(csv_path: Path) -> list[Transaction]:
    with csv_path.open(encoding="utf-8", newline="") as csv_file:
        reader = csv.DictReader(csv_file, delimiter=";")
        if reader.fieldnames is None:
            raise ValueError(f"{csv_path} is missing a CSV header")
        missing_columns = [name for name in _REQUIRED_COLUMNS if name not in reader.fieldnames]
        if missing_columns:
            raise ValueError(f"{csv_path} is missing columns: {', '.join(missing_columns)}")

        transactions: list[Transaction] = []
        for line_number, row in enumerate(reader, start=2):
            values = [row.get(column) for column in _REQUIRED_COLUMNS]
            if any(value is None for value in values):
                raise ValueError(f"{csv_path} has an incomplete row at line {line_number}")
            booking_date, payer, purpose, amount = values
            assert booking_date is not None
            assert payer is not None
            assert purpose is not None
            assert amount is not None
            try:
                parsed_date = datetime.strptime(booking_date, "%d.%m.%Y")
            except ValueError as error:
                raise ValueError(
                    f"{csv_path} has an invalid booking date at line {line_number}"
                ) from error
            transactions.append(
                Transaction(booking_date, payer, purpose, amount, parsed_date)
            )

    if not transactions:
        raise ValueError(f"{csv_path} contains no transactions")
    return transactions


def _header_story(transactions: list[Transaction]) -> list[Flowable]:
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="StatementBankName",
            parent=styles["Normal"],
            fontName=_FONT_BOLD,
            fontSize=14,
            leading=17,
        )
    )
    styles.add(
        ParagraphStyle(
            name="StatementTitle",
            parent=styles["Normal"],
            fontName=_FONT_BOLD,
            fontSize=12,
            leading=15,
        )
    )
    styles.add(
        ParagraphStyle(
            name="StatementHeaderDetail",
            parent=styles["Normal"],
            fontName=_FONT_REGULAR,
        )
    )
    earliest = min(transactions, key=lambda transaction: transaction.parsed_date)
    latest = max(transactions, key=lambda transaction: transaction.parsed_date)
    period = f"{earliest.booking_date} bis {latest.booking_date}"
    return [
        Paragraph(escape(_BANK_NAME), styles["StatementBankName"]),
        Paragraph("Kontoauszug", styles["StatementTitle"]),
        Paragraph(f"IBAN: {escape(_IBAN)}", styles["StatementHeaderDetail"]),
        Paragraph(f"Zeitraum: {escape(period)}", styles["StatementHeaderDetail"]),
        Spacer(1, 12),
    ]


def _paragraph_style(
    name: str,
    *,
    font_name: str | None = None,
    font_size: int = 8,
    leading: int = 10,
    alignment: int = 0,
) -> ParagraphStyle:
    return ParagraphStyle(
        name=name,
        fontName=font_name or _FONT_REGULAR,
        fontSize=font_size,
        leading=leading,
        alignment=alignment,
        splitLongWords=0,
    )


def _amount_total(transactions: list[Transaction]) -> Decimal:
    total = Decimal(0)
    for transaction in transactions:
        normalized_amount = transaction.amount.replace(".", "").replace(",", ".")
        try:
            amount = Decimal(normalized_amount)
        except InvalidOperation as error:
            raise ValueError(f"Invalid German amount: {transaction.amount!r}") from error
        if not amount.is_finite():
            raise ValueError(f"Invalid German amount: {transaction.amount!r}")
        total += amount
    return total


def _format_german_total(amount: Decimal) -> str:
    whole, fraction = format(amount, ",.2f").split(".")
    return f"{whole.replace(',', '.')},{fraction}"


def _table_story(transactions: list[Transaction]) -> list[Flowable]:
    header_style = _paragraph_style("TableHeader", font_name=_FONT_BOLD)
    amount_header_style = _paragraph_style(
        "TableAmountHeader",
        font_name=_FONT_BOLD,
        alignment=TA_RIGHT,
    )
    body_style = _paragraph_style("TableBody")
    amount_style = _paragraph_style(
        "TableAmount",
        alignment=TA_RIGHT,
    )
    rows = [
        [
            Paragraph("Buchungstag", header_style),
            Paragraph("Auftraggeber", header_style),
            Paragraph("Verwendungszweck", header_style),
            Paragraph("Betrag", amount_header_style),
        ]
    ]
    for transaction in transactions:
        rows.append(
            [
                Paragraph(escape(transaction.booking_date), body_style),
                Paragraph(escape(transaction.payer), body_style),
                Paragraph(escape(transaction.purpose), body_style),
                Paragraph(escape(transaction.amount), amount_style),
            ]
        )

    table = Table(
        rows,
        colWidths=[66, 156, 205, 78],
        rowHeights=[23] + [25] * len(transactions),
        repeatRows=1,
        hAlign="LEFT",
    )
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 1, colors.black),
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    total_text = _format_german_total(_amount_total(transactions))
    styles = getSampleStyleSheet()
    control_style = ParagraphStyle(
        name="ControlTotal",
        parent=styles["Normal"],
        fontName=_FONT_BOLD,
        fontSize=9,
        leading=12,
    )
    return [
        table,
        Spacer(1, 10),
        KeepTogether(
            [
                Paragraph(f"Anzahl Buchungen: {len(transactions)}", control_style),
                Paragraph(f"Summe Eingänge: {total_text} EUR", control_style),
            ]
        ),
    ]


def _block_story(transactions: list[Transaction]) -> list[Flowable]:
    transaction_style = _paragraph_style("TransactionBlock", font_size=9, leading=12)
    story = _header_story(transactions)
    for transaction in transactions:
        story.append(
            KeepTogether(
                [
                    Paragraph(
                        f"{escape(transaction.booking_date)}  {escape(transaction.payer)}",
                        transaction_style,
                    ),
                    Paragraph(
                        f"Verwendungszweck: {escape(transaction.purpose)}",
                        transaction_style,
                    ),
                    Paragraph(
                        f"Betrag: +{escape(transaction.amount)} EUR",
                        transaction_style,
                    ),
                    Spacer(1, 7),
                ]
            )
        )
    return story


def _write_pdf(path: Path, story: list[Flowable]) -> None:
    document = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=38,
        title=path.stem,
        author=_BANK_NAME,
    )
    document.build(story, canvasmaker=NumberedCanvas)


def generate_pdfs(csv_path: Path, out_dir: Path) -> list[Path]:
    """Create the table and block bank-statement PDFs and return their paths."""
    _register_fonts()
    transactions = _read_transactions(csv_path)
    out_dir.mkdir(parents=True, exist_ok=True)

    table_path = out_dir / "bank_statement_a.pdf"
    block_path = out_dir / "bank_statement_b.pdf"
    _write_pdf(table_path, _header_story(transactions) + _table_story(transactions))
    _write_pdf(block_path, _block_story(transactions))
    return [table_path, block_path]


def main() -> None:
    """Parse command-line arguments and generate the PDFs."""
    parser = argparse.ArgumentParser(
        description="Generate two PDF bank statements from a CSV file."
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=Path("data") / "output" / "bank_statement.csv",
        help="Input bank statement CSV.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("data") / "output",
        help="Directory for generated PDFs.",
    )
    args = parser.parse_args()
    for pdf_path in generate_pdfs(args.csv, args.out_dir):
        print(pdf_path)


if __name__ == "__main__":
    main()
