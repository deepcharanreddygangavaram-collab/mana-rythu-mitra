
import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Create a live Django superuser using temporary environment variables."

    def handle(self, *args, **options):
        username = os.environ.get("DJANGO_ADMIN_USERNAME")
        email = os.environ.get("DJANGO_ADMIN_EMAIL", "")
        password = os.environ.get("DJANGO_ADMIN_PASSWORD")

        if not username or not password:
            raise CommandError("Admin username or password is missing.")

        User = get_user_model()

        existing_user = User.objects.filter(username=username).first()

        if existing_user:
            if existing_user.is_staff and existing_user.is_superuser:
                self.stdout.write(
                    self.style.SUCCESS("This superuser already exists.")
                )
                return

            raise CommandError(
                "This username already exists but is not a superuser. "
                "Choose another username."
            )

        user = User.objects.create_superuser(
            username=username,
            email=email,
            password=password,
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Superuser '{user.username}' created successfully."
            )
        )
