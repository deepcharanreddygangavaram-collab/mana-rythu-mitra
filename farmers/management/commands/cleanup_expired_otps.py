"""
Management command to safely delete old expired, used, or invalidated OTPRecord rows.

Usage:
    python manage.py cleanup_expired_otps
    python manage.py cleanup_expired_otps --days 7
    python manage.py cleanup_expired_otps --dry-run
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from farmers.models import OTPRecord


class Command(BaseCommand):
    help = "Remove expired, used, or invalidated OTPRecord rows older than the retention window."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=1,
            help="Delete stale OTP records older than this many days (default: 1).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show how many records would be deleted without removing them.",
        )

    def handle(self, *args, **options):
        days = max(1, int(options["days"]))
        dry_run = bool(options["dry_run"])
        cutoff = timezone.now() - timedelta(days=days)

        qs = OTPRecord.objects.filter(created_at__lt=cutoff).filter(
            Q(is_used=True) | Q(is_invalidated=True) | Q(expires_at__lt=timezone.now())
        )
        count = qs.count()

        if dry_run:
            self.stdout.write(f"[DRY RUN] Would delete {count} stale OTP record(s) older than {days} day(s).")
            return

        deleted, _ = qs.delete()
        self.stdout.write(self.style.SUCCESS(f"Deleted {deleted} stale OTP record(s) older than {days} day(s)."))
