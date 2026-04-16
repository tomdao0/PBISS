from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    class Role(models.TextChoices):
        SUPERADMIN = 'superadmin', 'Super Admin'
        ADMIN = 'admin', 'Admin'
        USER = 'user', 'User'

    email = models.EmailField(unique=True)
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.USER,
        db_index=True,
    )
    azure_object_id = models.CharField(
        max_length=36, blank=True, null=True, unique=True,
        help_text='Azure AD user object ID',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['username']

    class Meta:
        verbose_name = 'User'
        verbose_name_plural = 'Users'
        indexes = [models.Index(fields=['role', 'is_active'])]

    def is_superadmin(self):
        return self.role == self.Role.SUPERADMIN

    def is_admin(self):
        return self.role == self.Role.ADMIN

    def is_tenant_user(self):
        return self.role == self.Role.USER

    def get_tenant(self):
        """Return the tenant this user belongs to (works for both admin and user)."""
        if self.is_admin():
            return self.admin_tenants.first()
        if self.is_tenant_user():
            membership = self.memberships.select_related('tenant').first()
            return membership.tenant if membership else None
        return None

    def __str__(self):
        return f'{self.email} ({self.get_role_display()})'
