from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.catalog.seed import seed_catalog


class Command(BaseCommand):
    help = "Seed or refresh the Damascus University catalogue (Medicine, Pharmacy, Dentistry)."

    @transaction.atomic
    def handle(self, *args, **options):
        seed_catalog(apps, stdout=self.stdout, stderr=self.stderr)
