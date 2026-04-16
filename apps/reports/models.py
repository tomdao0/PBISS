from django.db import models
from django.conf import settings


class PowerBIWorkspace(models.Model):
    workspace_id = models.CharField(max_length=36, unique=True)
    display_name = models.CharField(max_length=200)
    is_active = models.BooleanField(default=True)
    last_synced_at = models.DateTimeField(blank=True, null=True)

    def __str__(self):
        return self.display_name


class PowerBIReport(models.Model):
    report_id = models.CharField(max_length=36, unique=True, help_text='Power BI report GUID')
    dataset_id = models.CharField(max_length=36, blank=True, help_text='Underlying dataset GUID')
    workspace = models.ForeignKey(
        PowerBIWorkspace, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='reports',
    )
    display_name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    embed_url = models.URLField(max_length=500, blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, related_name='created_reports',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=['is_active'])]

    def __str__(self):
        return self.display_name


class TenantReportAssignment(models.Model):
    tenant = models.ForeignKey(
        'tenants.Tenant', on_delete=models.CASCADE,
        related_name='report_assignments',
    )
    report = models.ForeignKey(
        PowerBIReport, on_delete=models.CASCADE,
        related_name='tenant_assignments',
    )
    rls_role = models.CharField(
        max_length=100, blank=True,
        help_text='Power BI RLS role name (leave blank if no RLS)',
    )
    rls_username = models.CharField(
        max_length=200, blank=True,
        help_text='Effective identity username for RLS',
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, related_name='report_assignments_made',
    )
    assigned_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)
    folder_status = models.CharField(
        max_length=20,
        choices=[('pending', 'Pending'), ('moved', 'Moved'), ('failed', 'Failed')],
        default='pending',
    )
    folder_error = models.TextField(blank=True)

    class Meta:
        unique_together = [('tenant', 'report')]
        indexes = [models.Index(fields=['is_active'])]

    def __str__(self):
        return f'{self.report.display_name} → {self.tenant.name}'


class PowerBIReportPage(models.Model):
    report = models.ForeignKey(
        PowerBIReport, on_delete=models.CASCADE, related_name='pages'
    )
    page_name = models.CharField(max_length=100)   # internal: "ReportSection1"
    display_name = models.CharField(max_length=200)
    order = models.IntegerField(default=0)

    class Meta:
        unique_together = [('report', 'page_name')]
        ordering = ['order']

    def __str__(self):
        return f'{self.display_name} ({self.report.display_name})'


class GroupReportAccess(models.Model):
    class Status(models.TextChoices):
        PENDING    = 'pending',    'Pending'
        PROCESSING = 'processing', 'Processing'
        READY      = 'ready',      'Ready'
        FAILED     = 'failed',     'Failed'

    class FolderStatus(models.TextChoices):
        PENDING = 'pending', 'Pending'
        MOVED   = 'moved',   'Moved'
        FAILED  = 'failed',  'Failed'

    group = models.ForeignKey(
        'tenants.UserGroup', on_delete=models.CASCADE,
        related_name='report_accesses',
    )
    report = models.ForeignKey(
        PowerBIReport, on_delete=models.CASCADE,
        related_name='group_accesses',
    )
    tenant = models.ForeignKey(
        'tenants.Tenant', on_delete=models.CASCADE,
        related_name='group_report_accesses',
    )
    # Pages the group is allowed to see (internal page_name list)
    allowed_pages = models.JSONField(default=list)
    # Cloned report in Power BI workspace (only allowed pages)
    cloned_report_id = models.CharField(max_length=36, blank=True)
    cloned_workspace_id = models.CharField(max_length=36, blank=True)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    target_report_name = models.CharField(
        max_length=300, blank=True,
        help_text='Desired report name after rename: [Tenant - Group]_ReportName',
    )
    folder_status = models.CharField(
        max_length=20, choices=FolderStatus.choices,
        default=FolderStatus.PENDING,
    )
    folder_error = models.TextField(blank=True)
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, related_name='group_report_accesses_granted',
    )
    granted_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('group', 'report', 'tenant')]

    def __str__(self):
        return f'{self.group.name} → {self.report.display_name}'



class EmbedTokenLog(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
    )
    report = models.ForeignKey(PowerBIReport, on_delete=models.SET_NULL, null=True)
    tenant = models.ForeignKey(
        'tenants.Tenant', on_delete=models.SET_NULL, null=True,
    )
    token_id = models.CharField(max_length=36)
    expiration = models.DateTimeField()
    generated_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(blank=True, null=True)

    class Meta:
        indexes = [
            models.Index(fields=['user', 'generated_at']),
            models.Index(fields=['report', 'generated_at']),
        ]

    def __str__(self):
        return f'Token for {self.report} by {self.user} at {self.generated_at}'
