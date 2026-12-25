from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('users', '0005_pendingregistration')]

    operations = [
        migrations.AddField(
            model_name='pendingregistration',
            name='otp_channel',
            field=models.CharField(
                choices=[('email', 'Email'), ('sms', 'SMS')], default='email', max_length=5,
            ),
        ),
    ]
