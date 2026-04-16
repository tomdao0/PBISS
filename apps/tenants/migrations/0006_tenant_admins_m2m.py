from django.conf import settings
from django.db import migrations, models


def copy_admin_to_admins(apps, schema_editor):
    Tenant = apps.get_model('tenants', 'Tenant')
    for tenant in Tenant.objects.filter(admin__isnull=False):
        tenant.admins.add(tenant.admin_id)


class Migration(migrations.Migration):

    dependencies = [
        ('tenants', '0005_tenantstaffemail'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='tenant',
            name='admins',
            field=models.ManyToManyField(
                blank=True,
                limit_choices_to={'role': 'admin'},
                related_name='admin_tenants',
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RunPython(copy_admin_to_admins, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name='tenant',
            name='admin',
        ),
    ]
