from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounting.access import audit
from accounting.models import Owner


class Command(BaseCommand):
    help = "Designate the existing, verified login as primary accounting owner."

    def add_arguments(self, parser):
        parser.add_argument("username")

    @transaction.atomic
    def handle(self, *args, **options):
        user = get_user_model().objects.filter(username=options["username"], is_active=True).first()
        if user is None:
            raise CommandError("No active account exists with that username.")
        owner, created = Owner.objects.get_or_create(pk=1, defaults={"user": user})
        if owner.user_id != user.pk:
            raise CommandError("A different primary owner has already been designated.")
        if created:
            audit("owner_designated", user, username=user.username)
        self.stdout.write(f"Primary accounting owner: {user.username}")
