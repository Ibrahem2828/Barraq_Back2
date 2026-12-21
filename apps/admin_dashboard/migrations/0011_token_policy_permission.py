"""Permission for setting the welcome grant and the per-job token ceiling.

Granted to super_admin and finance, the same pair as `subscriptions.activate`:
both acts hand out paid value, and both leave an audit trail. Separate from
`payments.review` because reviewing one student's receipt is a much smaller
act than changing what every student is given. Additive and idempotent;
reversing removes only this permission.
"""

from django.db import migrations

CODE = 'tokens.configure'
NAME = 'Set the welcome token grant and the per-job token ceiling'
ROLES = ('super_admin', 'finance')


def grant(apps, schema_editor):
    AdminPermission = apps.get_model('admin_dashboard', 'AdminPermission')
    AdminRole = apps.get_model('admin_dashboard', 'AdminRole')
    permission, _ = AdminPermission.objects.get_or_create(
        code=CODE, defaults={'name': NAME, 'category': 'Payments', 'is_active': True}
    )
    for role in AdminRole.objects.filter(code__in=ROLES):
        role.permissions.add(permission)


def revoke(apps, schema_editor):
    apps.get_model('admin_dashboard', 'AdminPermission').objects.filter(code=CODE).delete()


class Migration(migrations.Migration):
    dependencies = [('admin_dashboard', '0010_wallet_permissions')]
    operations = [migrations.RunPython(grant, revoke)]
