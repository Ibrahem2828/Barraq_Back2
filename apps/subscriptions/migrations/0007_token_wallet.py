import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('subscriptions', '0006_subscription_activation'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='CashPayment',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('reference', models.CharField(db_index=True, max_length=64)),
                ('package', models.CharField(max_length=40)),
                ('quote', models.CharField(max_length=64)),
                ('amount', models.DecimalField(decimal_places=2, max_digits=16)),
                ('currency', models.CharField(max_length=3)),
                ('tokens', models.PositiveBigIntegerField()),
                ('digest', models.CharField(db_index=True, max_length=64)),
                ('preview', models.BinaryField()),
                ('state', models.CharField(db_index=True, default='pending', max_length=10)),
                ('reason', models.CharField(blank=True, max_length=400)),
                ('duplicate_ack', models.BooleanField(default=False)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('reviewed', models.DateTimeField(null=True)),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('reviewer', models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='TokenHold',
            fields=[
                ('job', models.UUIDField(primary_key=True, serialize=False)),
                ('maximum', models.PositiveBigIntegerField()),
                ('state', models.CharField(default='reserved', max_length=10)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='TokenEntry',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('delta', models.BigIntegerField()),
                ('kind', models.CharField(max_length=12)),
                ('created', models.DateTimeField(auto_now_add=True)),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('payment', models.OneToOneField(null=True, on_delete=django.db.models.deletion.PROTECT, to='subscriptions.cashpayment')),
                ('hold', models.OneToOneField(null=True, on_delete=django.db.models.deletion.PROTECT, to='subscriptions.tokenhold')),
            ],
        ),
        migrations.AddConstraint(
            model_name='cashpayment',
            constraint=models.UniqueConstraint(fields=('owner', 'reference'), name='cash_submission_once'),
        ),
        migrations.AddConstraint(
            model_name='cashpayment',
            constraint=models.UniqueConstraint(condition=models.Q(('state', 'credited')), fields=('reference',), name='cash_transfer_once'),
        ),
        migrations.AddConstraint(
            model_name='cashpayment',
            constraint=models.CheckConstraint(condition=models.Q(('amount__gt', 0), ('tokens__gt', 0)), name='cash_positive'),
        ),
        migrations.AddConstraint(
            model_name='cashpayment',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('reason', ''), ('reviewed__isnull', True), ('reviewer__isnull', True), ('state', 'pending')), models.Q(('reviewed__isnull', False), ('reviewer__isnull', False), models.Q(('owner', models.F('reviewer')), _negated=True), models.Q(models.Q(('reason', ''), ('state', 'credited')), models.Q(('state', 'rejected'), models.Q(('reason', ''), _negated=True)), _connector='OR')), _connector='OR'), name='cash_decision_valid'),
        ),
        migrations.AddConstraint(
            model_name='tokenhold',
            constraint=models.CheckConstraint(condition=models.Q(('maximum__gt', 0), ('state__in', ['reserved', 'settled', 'released'])), name='token_hold_valid'),
        ),
        migrations.AddConstraint(
            model_name='tokenentry',
            constraint=models.UniqueConstraint(condition=models.Q(('kind', 'welcome')), fields=('owner',), name='welcome_once_per_user'),
        ),
        migrations.AddConstraint(
            model_name='tokenentry',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('delta', 45000), ('hold__isnull', True), ('kind', 'welcome'), ('payment__isnull', True)), models.Q(('delta__gt', 0), ('hold__isnull', True), ('kind', 'cash'), ('payment__isnull', False)), models.Q(('delta__lt', 0), ('hold__isnull', False), ('kind', 'usage'), ('payment__isnull', True)), _connector='OR'), name='token_source_valid'),
        ),
    ]
