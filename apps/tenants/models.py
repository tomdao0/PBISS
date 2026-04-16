from django.db import models
from django.conf import settings


class Tenant(models.Model):
    name = models.CharField(max_length=150, unique=True)
    slug = models.SlugField(max_length=150, unique=True)
    admins = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name='admin_tenants',
        limit_choices_to={'role': 'admin'},
    )
    logo = models.ImageField(upload_to='tenant_logos/', blank=True, null=True)
    source_database = models.CharField(max_length=100, blank=True, help_text='SQL Server database used to import staff emails')
    azure_group_id = models.CharField(max_length=36, blank=True, null=True)
    azure_group_name = models.CharField(max_length=150, blank=True)
    pbi_folder_id = models.CharField(
        max_length=36, blank=True, default='',
        help_text='Fabric workspace folder ID for this tenant (top-level)',
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['is_active'])]

    def __str__(self):
        return self.name

    def get_member_count(self):
        return self.memberships.filter(user__is_active=True).count()


class TenantStaffEmail(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name='staff_emails')
    email = models.EmailField()
    staff_name = models.CharField(max_length=200, blank=True)

    class Meta:
        unique_together = [('tenant', 'email')]

    def __str__(self):
        return f'{self.email} ({self.tenant.name})'


class TenantEmailDomain(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name='email_domains')
    domain = models.CharField(max_length=100)  # stored without @, e.g. "gmail.com"

    class Meta:
        unique_together = [('tenant', 'domain')]

    def __str__(self):
        return f'@{self.domain}'


class UserGroup(models.Model):
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name='user_groups'
    )
    name = models.CharField(max_length=100)
    pbi_folder_id = models.CharField(
        max_length=36, blank=True, default='',
        help_text='Fabric workspace subfolder ID for this group (inside tenant folder)',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, related_name='created_groups',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('tenant', 'name')]

    def __str__(self):
        return f'{self.name} ({self.tenant.name})'

    def get_member_count(self):
        return self.members.count()


class UserGroupMembership(models.Model):
    group = models.ForeignKey(
        UserGroup, on_delete=models.CASCADE, related_name='members'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='group_memberships',
    )
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('group', 'user')]

    def __str__(self):
        return f'{self.user.email} → {self.group.name}'


class TenantMembership(models.Model):
    class SyncStatus(models.TextChoices):
        PENDING = 'pending', 'Pending'
        SYNCED = 'synced', 'Synced'
        FAILED = 'failed', 'Failed'
        SKIPPED = 'skipped', 'Skipped (No Azure)'

    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name='memberships'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='memberships',
        limit_choices_to={'role': 'user'},
    )
    added_at = models.DateTimeField(auto_now_add=True)
    azure_sync_status = models.CharField(
        max_length=20,
        choices=SyncStatus.choices,
        default=SyncStatus.PENDING,
    )
    azure_sync_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        unique_together = [('tenant', 'user')]
        indexes = [models.Index(fields=['azure_sync_status'])]

    def __str__(self):
        return f'{self.user.email} → {self.tenant.name}'
