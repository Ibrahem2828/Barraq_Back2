"""Backfill ``student_category`` on profiles that predate the simplified onboarding.

Before the explicit category, the faculty lived on ``education_stage.faculty``
(health faculties) and every other stage was a school stage.
"""

from django.db import migrations


def backfill(apps, schema_editor):
    StudentProfile = apps.get_model("students", "StudentProfile")
    profiles = StudentProfile.objects.select_related("education_stage").all()
    for profile in profiles:
        if profile.student_category:
            continue
        stage = profile.education_stage
        if stage is None:
            continue
        if stage.faculty in ("medicine", "pharmacy", "dentistry"):
            category = stage.faculty
        else:
            category = "school"
        profile.student_category = category
        profile.save(update_fields=["student_category"])


class Migration(migrations.Migration):
    dependencies = [
        ("students", "0005_studentprofile_school_branch_and_more"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
