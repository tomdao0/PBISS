import json
import jwt
from jwt import PyJWKClient
from django.contrib.auth import login, logout
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import redirect, render, get_object_or_404
from django.contrib import messages
from django.views import View
from django.urls import reverse
from django.conf import settings

from django.utils.text import slugify

from .decorators import SuperAdminRequiredMixin
from .models import User
from .forms import LoginForm, TenantForm, TenantStep1Form, TenantAssignAdminForm


class LoginView(View):
    template_name = 'accounts/login.html'

    def get(self, request):
        if request.user.is_authenticated:
            return redirect('accounts:dashboard')
        return render(request, self.template_name, {
            'form': LoginForm(),
            'azure_client_id': settings.AZURE_CLIENT_ID,
            'azure_tenant_id': settings.AZURE_TENANT_ID,
        })

    def post(self, request):
        form = LoginForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            login(request, user)
            next_url = request.GET.get('next', 'accounts:dashboard')
            return redirect(next_url)
        return render(request, self.template_name, {'form': form})


class LogoutView(LoginRequiredMixin, View):
    def post(self, request):
        logout(request)
        return redirect('accounts:login')


class DashboardRedirectView(LoginRequiredMixin, View):
    def get(self, request):
        role_map = {
            'superadmin': 'superadmin:dashboard',
            'admin': 'admin_panel:dashboard',
            'user': 'reports:dashboard',
        }
        url_name = role_map.get(request.user.role, 'accounts:login')
        return redirect(url_name)



class TenantListView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'superadmin/tenants/list.html'

    def get(self, request):
        from apps.tenants.models import Tenant, TenantStaffEmail
        tenants = Tenant.objects.prefetch_related('email_domains', 'admins').order_by('name')
        all_admins = User.objects.filter(role=User.Role.ADMIN).order_by('email')
        # attach staff email suggestions to each tenant
        staff_by_tenant = {}
        for se in TenantStaffEmail.objects.values('tenant_id', 'email', 'staff_name'):
            staff_by_tenant.setdefault(se['tenant_id'], []).append(se)
        tenant_list = list(tenants)
        for t in tenant_list:
            t.staff_email_suggestions = staff_by_tenant.get(t.pk, [])
        return render(request, self.template_name, {
            'tenants': tenant_list,
            'all_admins': all_admins,
        })


class TenantCreateView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    """Step 1: name, logo, source database, email domains, Azure AD group."""
    template_name = 'superadmin/tenants/create.html'

    def _db_choices(self):
        try:
            from apps.tenants.db_service import list_databases
            return list_databases()
        except Exception:
            return []

    def get(self, request):
        form = TenantStep1Form(db_choices=self._db_choices())
        return render(request, self.template_name, {'form': form})

    def post(self, request):
        db_choices = self._db_choices()
        form = TenantStep1Form(request.POST, request.FILES, db_choices=db_choices)
        if not form.is_valid():
            return render(request, self.template_name, {'form': form})

        from apps.tenants.models import Tenant, TenantEmailDomain
        from apps.tenants.services import AzureADService

        name = form.cleaned_data['name']
        slug = slugify(name)
        if Tenant.objects.filter(name__iexact=name).exists():
            form.add_error('name', 'A tenant with this name already exists.')
            return render(request, self.template_name, {'form': form})

        azure_group_id = ''
        azure_group_name = ''
        action = form.cleaned_data.get('azure_group_action', 'none')
        if action == 'create':
            try:
                group_data = AzureADService().create_group(
                    display_name=f'PBI-{name}',
                    mail_nickname=f'pbi-{slug}',
                )
                azure_group_id = group_data.get('id', '')
                azure_group_name = group_data.get('displayName', '')
                messages.success(request, f"Azure AD group '{azure_group_name}' created.")
            except Exception as exc:
                messages.warning(request, f'Azure group creation failed: {exc}')
        elif action == 'assign':
            try:
                group_data = AzureADService().get_group(form.cleaned_data['azure_group_id'])
                azure_group_id = group_data.get('id', '')
                azure_group_name = group_data.get('displayName', '')
            except Exception as exc:
                azure_group_id = form.cleaned_data.get('azure_group_id', '')
                messages.warning(request, f'Could not verify Azure group: {exc}')

        tenant = Tenant.objects.create(
            name=name,
            slug=slug,
            source_database=form.cleaned_data['source_database'],
            azure_group_id=azure_group_id,
            azure_group_name=azure_group_name,
        )
        if form.cleaned_data.get('logo'):
            tenant.logo = form.cleaned_data['logo']
            tenant.save(update_fields=['logo'])

        for domain in form.get_domains():
            TenantEmailDomain.objects.get_or_create(tenant=tenant, domain=domain)

        # Auto-create PBI workspace folder for this tenant (silent fail)
        workspace_id = settings.PBI_WORKSPACE_ID
        if workspace_id:
            try:
                from apps.reports.services import FabricService
                folder_id = FabricService().ensure_folder(workspace_id, name)
                tenant.pbi_folder_id = folder_id
                tenant.save(update_fields=['pbi_folder_id'])
                messages.success(request, f"Power BI folder '{name}' created in workspace.")
            except Exception as exc:
                messages.warning(request, f"Tenant created but Power BI folder creation failed: {exc}")

        return redirect('superadmin:tenant_import_users', pk=tenant.pk)


class TenantImportUsersView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    """Step 2: preview staff emails from source DB and confirm user import."""
    template_name = 'superadmin/tenants/import_users.html'

    def _get_tenant(self, pk):
        from apps.tenants.models import Tenant
        return get_object_or_404(Tenant, pk=pk)

    def get(self, request, pk):
        tenant = self._get_tenant(pk)
        domains = list(tenant.email_domains.values_list('domain', flat=True))
        staff_list = []
        error = None
        if tenant.source_database and domains:
            try:
                from apps.tenants.db_service import get_staff_emails
                staff_list = get_staff_emails(tenant.source_database, domains)
            except Exception as exc:
                error = str(exc)
        return render(request, self.template_name, {
            'tenant': tenant,
            'staff_list': staff_list,
            'domains': domains,
            'error': error,
        })

    def post(self, request, pk):
        tenant = self._get_tenant(pk)
        domains = list(tenant.email_domains.values_list('domain', flat=True))

        if not tenant.source_database or not domains:
            messages.error(request, 'Tenant has no source database or email domains configured.')
            return redirect('superadmin:tenant_list')

        try:
            from apps.tenants.db_service import get_staff_emails
            staff_list = get_staff_emails(tenant.source_database, domains)
        except Exception as exc:
            messages.error(request, f'Failed to query staff emails: {exc}')
            return redirect('superadmin:tenant_import_users', pk=pk)

        from apps.tenants.models import TenantStaffEmail

        created_count = 0
        skipped_count = 0
        for staff_name, email in staff_list:
            if not email:
                continue
            _, created = TenantStaffEmail.objects.get_or_create(
                tenant=tenant,
                email=email.lower().strip(),
                defaults={'staff_name': (staff_name or '').strip()},
            )
            if created:
                created_count += 1
            else:
                skipped_count += 1

        messages.success(
            request,
            f"Import complete: {created_count} email(s) imported, {skipped_count} already existed.",
        )
        return redirect('superadmin:tenant_list')


class TenantEditView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'superadmin/tenants/edit.html'

    def _get_tenant(self, pk):
        from apps.tenants.models import Tenant
        return get_object_or_404(Tenant, pk=pk)

    def get(self, request, pk):
        tenant = self._get_tenant(pk)
        existing_domains = ', '.join(tenant.email_domains.values_list('domain', flat=True))
        initial = {
            'name': tenant.name,
            'email_domains': existing_domains,
            'azure_group_action': 'assign' if tenant.azure_group_id else 'none',
            'azure_group_id': tenant.azure_group_id or '',
        }
        form = TenantForm(initial=initial)
        return render(request, self.template_name, {'form': form, 'tenant': tenant})

    def post(self, request, pk):
        from apps.tenants.models import Tenant, TenantEmailDomain
        from apps.tenants.services import AzureADService
        tenant = self._get_tenant(pk)
        form = TenantForm(request.POST, request.FILES)
        if not form.is_valid():
            return render(request, self.template_name, {'form': form, 'tenant': tenant})

        name = form.cleaned_data['name']
        if Tenant.objects.filter(name__iexact=name).exclude(pk=pk).exists():
            form.add_error('name', 'A tenant with this name already exists.')
            return render(request, self.template_name, {'form': form, 'tenant': tenant})

        tenant.name = name
        tenant.slug = slugify(name)
        if form.cleaned_data.get('logo'):
            tenant.logo = form.cleaned_data['logo']

        action = form.cleaned_data.get('azure_group_action', 'none')
        if action == 'create' and not tenant.azure_group_id:
            try:
                group_data = AzureADService().create_group(
                    display_name=f'PBI-{name}',
                    mail_nickname=f'pbi-{slugify(name)}',
                )
                tenant.azure_group_id = group_data.get('id', '')
                tenant.azure_group_name = group_data.get('displayName', '')
                messages.success(request, f"Azure AD group '{tenant.azure_group_name}' created.")
            except Exception as exc:
                messages.warning(request, f'Azure group creation failed: {exc}')
        elif action == 'assign':
            gid = form.cleaned_data.get('azure_group_id', '')
            if gid and gid != tenant.azure_group_id:
                try:
                    group_data = AzureADService().get_group(gid)
                    tenant.azure_group_id = group_data.get('id', '')
                    tenant.azure_group_name = group_data.get('displayName', '')
                except Exception as exc:
                    tenant.azure_group_id = gid
                    messages.warning(request, f'Could not verify Azure group: {exc}')
        elif action == 'none':
            tenant.azure_group_id = ''
            tenant.azure_group_name = ''

        tenant.save()

        tenant.email_domains.all().delete()
        for domain in form.get_domains():
            TenantEmailDomain.objects.create(tenant=tenant, domain=domain)

        messages.success(request, f"Tenant '{tenant.name}' updated.")
        return redirect('superadmin:tenant_list')


class TenantDeleteView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    def post(self, request, pk):
        from apps.tenants.models import Tenant
        from apps.reports.models import GroupReportAccess
        tenant = get_object_or_404(Tenant, pk=pk)
        name = tenant.name

        # 1. Delete cloned sub-reports from PBI workspace
        for ga in GroupReportAccess.objects.filter(tenant=tenant, cloned_report_id__gt=''):
            if ga.cloned_workspace_id:
                try:
                    from apps.reports.services import PowerBIService
                    PowerBIService().delete_report(ga.cloned_workspace_id, ga.cloned_report_id)
                except Exception:
                    pass

        # 2. Collect IDs before cascade deletes them
        member_ids = list(tenant.memberships.values_list('user_id', flat=True))
        admin_ids = list(tenant.admins.values_list('pk', flat=True))

        # 3. Delete tenant (cascades: TenantStaffEmail, TenantEmailDomain, UserGroup,
        #    TenantMembership, TenantReportAssignment, GroupReportAccess)
        tenant.delete()

        # 4. Delete user and admin accounts that belonged to this tenant
        User.objects.filter(pk__in=member_ids, role=User.Role.USER).delete()
        User.objects.filter(pk__in=admin_ids, role=User.Role.ADMIN).delete()

        messages.success(request, f"Tenant '{name}' and all associated data deleted.")
        return redirect('superadmin:tenant_list')


class TenantAssignAdminView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    def post(self, request, pk):
        from apps.tenants.models import Tenant
        tenant = get_object_or_404(Tenant, pk=pk)
        action = request.POST.get('action')

        if action == 'remove':
            admin_pk = request.POST.get('admin_pk')
            try:
                admin_user = User.objects.get(pk=admin_pk, role=User.Role.ADMIN)
                tenant.admins.remove(admin_user)
                messages.success(request, f"Admin '{admin_user.email}' removed from '{tenant.name}'.")
            except User.DoesNotExist:
                messages.error(request, 'Admin not found.')

        elif action == 'add':
            admin_pk = request.POST.get('admin_pk')
            try:
                admin_user = User.objects.get(pk=admin_pk, role=User.Role.ADMIN)
                tenant.admins.add(admin_user)
                messages.success(request, f"Admin '{admin_user.email}' added to '{tenant.name}'.")
            except User.DoesNotExist:
                messages.error(request, 'Admin not found.')

        elif action == 'add_email':
            email = request.POST.get('email', '').strip().lower()
            if not email:
                messages.error(request, 'Email is required.')
            else:
                admin_user, created = User.objects.get_or_create(
                    email=email,
                    defaults={
                        'username': email,
                        'role': User.Role.ADMIN,
                    },
                )
                if created:
                    admin_user.set_unusable_password()
                    admin_user.save(update_fields=['password'])
                tenant.admins.add(admin_user)
                verb = 'created and added' if created else 'added'
                messages.success(request, f"Admin '{email}' {verb} to '{tenant.name}'.")

        return redirect('superadmin:tenant_list')


class SuperAdminDashboardView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'superadmin/dashboard.html'

    def get(self, request):
        from apps.tenants.models import Tenant
        from apps.reports.models import PowerBIReport, TenantReportAssignment

        context = {
            'total_users': User.objects.filter(role=User.Role.USER).count(),
            'total_tenants': Tenant.objects.count(),
            'unassigned_tenants': Tenant.objects.filter(admins__isnull=True).count(),
            'total_reports': PowerBIReport.objects.filter(is_active=True).count(),
            'total_assignments': TenantReportAssignment.objects.filter(is_active=True).count(),
        }
        return render(request, self.template_name, context)


# ── Microsoft OAuth2 — Client-side PKCE, server verifies id_token via JWKS ───

_jwks_client: PyJWKClient | None = None


def _get_jwks_client() -> PyJWKClient:
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = PyJWKClient(
            f'https://login.microsoftonline.com/{settings.AZURE_TENANT_ID}/discovery/v2.0/keys'
        )
    return _jwks_client


class OAuth2VerifyView(View):
    """
    Receives the id_token produced by the browser's client-side PKCE flow.
    Verifies the JWT signature using Microsoft's JWKS public keys — the
    access_token never leaves the browser or touches this server.
    On success, creates a Django session for the matched user.
    """

    def post(self, request):
        from django.http import JsonResponse

        try:
            body = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return JsonResponse({'error': 'Invalid request body.'}, status=400)

        id_token = body.get('id_token', '').strip()
        if not id_token:
            return JsonResponse({'error': 'Missing id_token.'}, status=400)

        # Verify JWT signature + audience + issuer + expiry via Microsoft JWKS
        try:
            signing_key = _get_jwks_client().get_signing_key_from_jwt(id_token)
            claims = jwt.decode(
                id_token,
                signing_key.key,
                algorithms=['RS256'],
                audience=settings.AZURE_CLIENT_ID,
                issuer=f'https://login.microsoftonline.com/{settings.AZURE_TENANT_ID}/v2.0',
            )
        except Exception as exc:
            return JsonResponse({'error': f'Token verification failed: {exc}'}, status=400)

        email = (
            claims.get('preferred_username')
            or claims.get('email')
            or claims.get('upn')
            or ''
        ).lower().strip()

        if not email:
            return JsonResponse({'error': 'Could not retrieve email from token.'}, status=400)

        try:
            user = User.objects.get(email__iexact=email, is_active=True)
        except User.DoesNotExist:
            return JsonResponse(
                {
                    'error': f'No active account found for "{email}". Please sign in with a different account.',
                    'wrong_email': email,
                },
                status=403,
            )

        if user.is_superadmin():
            return JsonResponse(
                {'error': 'SuperAdmin must log in with email and password.'},
                status=403,
            )

        azure_oid = claims.get('oid', '')
        if azure_oid and not user.azure_object_id:
            user.azure_object_id = azure_oid
            user.save(update_fields=['azure_object_id'])

        login(request, user, backend='django.contrib.auth.backends.ModelBackend')

        return JsonResponse({
            'logged_in': True,
            'redirect_url': request.build_absolute_uri(reverse('accounts:dashboard')),
        })
