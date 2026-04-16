from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('tenants', '0003_tenant_logo_domains_nullable_admin'),
    ]

    operations = [
        migrations.AddField(
            model_name='tenant',
            name='source_database',
            field=models.CharField(
                blank=True,
                default='',
                help_text='SQL Server database used to import staff emails',
                max_length=100,
            ),
            preserve_default=False,
        ),
    ]
