from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .models import User


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ('email', 'first_name', 'last_name', 'role', 'is_active', 'date_joined')
    list_filter = ('role', 'is_active')
    search_fields = ('email', 'first_name', 'last_name')
    ordering = ('-date_joined',)
    fieldsets = BaseUserAdmin.fieldsets + (
        ('Role & Azure', {'fields': ('role', 'azure_object_id')}),
    )
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        ('Role & Azure', {'fields': ('role', 'azure_object_id')}),
    )
