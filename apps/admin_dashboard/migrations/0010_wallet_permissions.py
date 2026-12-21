from django.db import migrations


def add(apps, schema_editor):
    permission = apps.get_model('admin_dashboard', 'AdminPermission')
    for code in ('payments.review', 'payments.export'):
        permission.objects.create(code=code, name=code, category='Payments', is_active=True)


def reverse(apps, schema_editor):
    apps.get_model('admin_dashboard', 'AdminPermission').objects.filter(
        code__in=['payments.review','payments.export']).delete()


class Migration(migrations.Migration):
    dependencies = [('admin_dashboard', '0009_subscription_activation_permission')]
    operations = [migrations.RunPython(add, reverse)]
