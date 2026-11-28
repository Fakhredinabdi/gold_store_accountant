from getpass import getpass

from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction


class Command(BaseCommand):
    help = "Create an individual shop login."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--name", default="")
        parser.add_argument("--manager", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        user = get_user_model()(username=options["username"], first_name=options["name"])
        password = getpass("Password: ")
        if password != getpass("Confirm password: "):
            raise CommandError("Passwords differ.")
        try:
            password_validation.validate_password(password, user)
            user.set_password(password)
            user.full_clean()
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from error
        user.save()
        if options["manager"]:
            user.groups.add(Group.objects.get_or_create(name="managers")[0])
        self.stdout.write(self.style.SUCCESS(f"Created {user.username}."))
