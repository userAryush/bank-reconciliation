from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from ledger.models import Customer, Invoice, Payment


@pytest.mark.django_db
def test_reset_payments_and_refuse_when_debug_is_false():
    customer = Customer.objects.create(customer_id="RESET-001", name="Reset Test")
    invoice = Invoice.objects.create(
        invoice_number="INV-RESET-0001",
        customer=customer,
        amount=Decimal("100.00"),
        due_date="2025-01-31",
        status=Invoice.Status.PAID,
    )
    Payment.objects.create(
        invoice=invoice,
        amount=Decimal("100.00"),
        reference="test payment",
        idempotency_key="reset-test-payment",
    )

    output = StringIO()
    with override_settings(DEBUG=True):
        call_command("reset_payments", stdout=output)

    invoice.refresh_from_db()
    assert Payment.objects.count() == 0
    assert invoice.status == Invoice.Status.OPEN
    assert "Deleted 1 payment(s)." in output.getvalue()

    Payment.objects.create(
        invoice=invoice,
        amount=Decimal("25.00"),
        reference="preserve when refused",
        idempotency_key="reset-test-refusal-payment",
    )
    invoice.status = Invoice.Status.PARTIALLY_PAID
    invoice.save(update_fields=["status"])

    with override_settings(DEBUG=False):
        with pytest.raises(CommandError, match="DEBUG=True"):
            call_command("reset_payments")

    invoice.refresh_from_db()
    assert Payment.objects.count() == 1
    assert invoice.status == Invoice.Status.PARTIALLY_PAID
