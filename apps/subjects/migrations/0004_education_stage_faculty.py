from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('subjects', '0003_seed_baccalaureate_subjects'),
    ]

    operations = [
        migrations.AddField(
            model_name='educationstage',
            name='faculty',
            field=models.CharField(
                blank=True,
                choices=[('medicine', 'Medicine'), ('pharmacy', 'Pharmacy'), ('dentistry', 'Dentistry')],
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='educationstage',
            name='study_year',
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
    ]
