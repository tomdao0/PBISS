from django.contrib import admin
from .models import PowerBIWorkspace, PowerBIReport, TenantReportAssignment, EmbedTokenLog


@admin.register(PowerBIWorkspace)
class WorkspaceAdmin(admin.ModelAdmin):
    list_display = ('display_name', 'workspace_id', 'is_active', 'last_synced_at')
    list_filter = ('is_active',)


class AssignmentInline(admin.TabularInline):
    model = TenantReportAssignment
    extra = 0
    readonly_fields = ('assigned_at',)


@admin.register(PowerBIReport)
class ReportAdmin(admin.ModelAdmin):
    list_display = ('display_name', 'workspace', 'is_active', 'created_at')
    list_filter = ('is_active', 'workspace')
    search_fields = ('display_name', 'report_id')
    inlines = [AssignmentInline]


@admin.register(TenantReportAssignment)
class AssignmentAdmin(admin.ModelAdmin):
    list_display = ('report', 'tenant', 'is_active', 'assigned_at')
    list_filter = ('is_active', 'tenant')


@admin.register(EmbedTokenLog)
class TokenLogAdmin(admin.ModelAdmin):
    list_display = ('user', 'report', 'tenant', 'generated_at', 'expiration')
    list_filter = ('tenant', 'report')
    readonly_fields = ('generated_at',)
