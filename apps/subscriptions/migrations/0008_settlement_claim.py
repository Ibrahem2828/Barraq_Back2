from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('subscriptions', '0007_token_wallet'),
    ]

    operations = [
        migrations.CreateModel(
            name='SettlementClaim',
            fields=[
                ('key', models.CharField(max_length=120, primary_key=True, serialize=False)),
                ('purpose', models.CharField(max_length=12)),
                ('created', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'constraints': [models.CheckConstraint(condition=models.Q(('purpose__in', ['subscription', 'wallet'])), name='settlement_purpose')],
            },
        ),
    ]
