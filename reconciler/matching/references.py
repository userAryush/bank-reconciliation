import re


INVOICE_NUMBER_PATTERN = re.compile(r"INV-\d{4}-\d{4}", re.IGNORECASE)


def extract_invoice_numbers(text: str) -> list[str]:
    if not isinstance(text, str):
        return []

    invoice_numbers: list[str] = []
    seen: set[str] = set()
    for match in INVOICE_NUMBER_PATTERN.finditer(text):
        invoice_number = match.group(0).upper()
        if invoice_number not in seen:
            seen.add(invoice_number)
            invoice_numbers.append(invoice_number)
    return invoice_numbers
