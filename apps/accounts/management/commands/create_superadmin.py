from django.core.management.base import BaseCommand
from django.conf import settings


class Command(BaseCommand):
    help = 'Idempotently create the single SuperAdmin account from settings'

    def handle(self, *args, **options):
        from apps.accounts.models import User

        if User.objects.filter(role=User.Role.SUPERADMIN).exists():
            self.stdout.write(self.style.WARNING('SuperAdmin already exists. Skipping.'))
            return

        email = settings.SUPERADMIN_EMAIL
        password = settings.SUPERADMIN_PASSWORD
        username = settings.SUPERADMIN_USERNAME

        user = User.objects.create_superuser(
            username=username,
            email=email,
            password=password,
        )
        user.role = User.Role.SUPERADMIN
        user.save(update_fields=['role'])

        self.stdout.write(self.style.SUCCESS(f"SuperAdmin '{email}' created successfully."))
