from django.contrib import admin
from .models import Tenant, TenantMembership


class MembershipInline(admin.TabularInline):
    model = TenantMembership
    extra = 0
    readonly_fields = ('added_at', 'azure_sync_status', 'azure_sync_at')


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ('name', 'azure_group_name', 'is_active', 'created_at')
    list_filter = ('is_active',)
    search_fields = ('name',)
    inlines = [MembershipInline]


@admin.register(TenantMembership)
class TenantMembershipAdmin(admin.ModelAdmin):
    list_display = ('user', 'tenant', 'azure_sync_status', 'added_at')
    list_filter = ('azure_sync_status', 'tenant')
    search_fields = ('user__email', 'tenant__name')
