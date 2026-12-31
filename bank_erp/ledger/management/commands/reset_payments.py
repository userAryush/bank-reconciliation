from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ledger.models import Invoice, Payment


class Command(BaseCommand):
    help = "Delete all payments and reopen invoices (DEBUG only)."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("reset_payments can only run when DEBUG=True.")

        with transaction.atomic():
            deleted_count = Payment.objects.count()
            Payment.objects.all().delete()
            Invoice.objects.all().update(status=Invoice.Status.OPEN)

        self.stdout.write(
            self.style.SUCCESS(f"Deleted {deleted_count} payment(s).")
        )
