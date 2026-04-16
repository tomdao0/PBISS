from django.shortcuts import redirect
from django.contrib import messages


class RoleRequiredMixin:
    allowed_roles = []

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect('accounts:login')
        if request.user.role not in self.allowed_roles:
            messages.error(request, 'You do not have permission to access this page.')
            return redirect('accounts:dashboard')
        return super().dispatch(request, *args, **kwargs)


class SuperAdminRequiredMixin(RoleRequiredMixin):
    allowed_roles = ['superadmin']


class AdminRequiredMixin(RoleRequiredMixin):
    allowed_roles = ['admin']

    def dispatch(self, request, *args, **kwargs):
        result = super().dispatch(request, *args, **kwargs)
        # If super already redirected (not authenticated / wrong role), return as-is
        if hasattr(result, 'status_code') and result.status_code in (301, 302):
            return result
        # Admin must be assigned to at least one tenant
        if not request.user.admin_tenants.exists():
            messages.error(request, 'Your account has not been assigned to a tenant yet. Please contact your Super Admin.')
            from django.contrib.auth import logout
            logout(request)
            return redirect('accounts:login')
        return result


