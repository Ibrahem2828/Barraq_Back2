"""Seed the Damascus University catalogue (Medicine, Pharmacy, Dentistry).

The data lives in ``apps.catalog.curriculum_data`` and is applied through the
same ``seed_catalog`` function the ``seed_catalog`` management command uses.
"""

from django.db import migrations

from apps.catalog.seed import seed_catalog


def seed(apps, schema_editor):
    seed_catalog(apps)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0001_initial"),
        ("subjects", "0006_seed_school_and_university_stages"),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
