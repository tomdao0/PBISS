from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import redirect, render, get_object_or_404
from django.contrib import messages
from django.views import View
from django.utils import timezone

from apps.accounts.decorators import AdminRequiredMixin
from apps.accounts.models import User
from apps.accounts.forms import TenantUserCreateForm
from .models import Tenant, TenantMembership, UserGroup, UserGroupMembership
from django.http import JsonResponse
import json
from apps.reports.models import (
    PowerBIReport, TenantReportAssignment,
    PowerBIReportPage, GroupReportAccess,
)


def _rename_and_move_ga(ga, tenant, group):
    """
    Rename the cloned report to [Tenant - Group]_ReportName and move it into
    the Tenant / Group subfolder in the Power BI workspace.
    Updates ga.folder_status / ga.folder_error in-place (saves to DB).
    Always silently catches errors so the caller's main flow is never blocked.
    """
    from django.conf import settings as _settings
    workspace_id = ga.cloned_workspace_id or _settings.PBI_WORKSPACE_ID
    if not workspace_id or not ga.cloned_report_id:
        return

    try:
        from apps.reports.services import FabricService
        fabric = FabricService()

        # 1. Ensure tenant top-level folder
        tenant_folder_id = tenant.pbi_folder_id
        if not tenant_folder_id:
            tenant_folder_id = fabric.ensure_folder(workspace_id, tenant.name)
            tenant.pbi_folder_id = tenant_folder_id
            tenant.save(update_fields=['pbi_folder_id'])

        # 2. Ensure group subfolder inside tenant folder
        group_folder_id = group.pbi_folder_id
        if not group_folder_id:
            group_folder_id = fabric.ensure_folder(workspace_id, group.name, tenant_folder_id)
            group.pbi_folder_id = group_folder_id
            group.save(update_fields=['pbi_folder_id'])

        # 3. Rename report
        if ga.target_report_name:
            fabric.rename_item(workspace_id, ga.cloned_report_id, ga.target_report_name)

        # 4. Move report to group subfolder
        fabric.move_item_to_folder(workspace_id, ga.cloned_report_id, group_folder_id)

        ga.folder_status = GroupReportAccess.FolderStatus.MOVED
        ga.folder_error = ''
        ga.save(update_fields=['folder_status', 'folder_error'])

    except Exception as exc:
        ga.folder_status = GroupReportAccess.FolderStatus.FAILED
        ga.folder_error = str(exc)
        ga.save(update_fields=['folder_status', 'folder_error'])


class AdminDashboardView(AdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'admin_panel/dashboard.html'

    def get(self, request):
        tenant = request.user.admin_tenants.first()
        memberships = TenantMembership.objects.filter(tenant=tenant).select_related('user')
        assignments = tenant.report_assignments.filter(is_active=True).select_related('report')

        context = {
            'tenant': tenant,
            'total_users': memberships.count(),
            'active_users': memberships.filter(user__is_active=True).count(),
            'synced_users': memberships.filter(azure_sync_status='synced').count(),
            'total_reports': assignments.count(),
            'recent_members': memberships.order_by('-added_at')[:5],
        }
        return render(request, self.template_name, context)


class UserListView(AdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'admin_panel/users/list.html'

    def get(self, request):
        tenant = request.user.admin_tenants.first()
        memberships = (
            TenantMembership.objects
            .filter(tenant=tenant)
            .select_related('user')
            .order_by('-added_at')
        )
        return render(request, self.template_name, {'tenant': tenant, 'memberships': memberships})


class UserCreateView(AdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'admin_panel/users/create.html'

    def get(self, request):
        tenant = request.user.admin_tenants.first()
        from .models import TenantStaffEmail
        existing_emails = set(
            TenantMembership.objects.filter(tenant=tenant)
            .values_list('user__email', flat=True)
        )
        staff_emails = [
            s for s in TenantStaffEmail.objects.filter(tenant=tenant)
                                                .order_by('staff_name', 'email')
                                                .values('email', 'staff_name')
            if s['email'] not in existing_emails
        ]
        domains = list(tenant.email_domains.values_list('domain', flat=True))
        return render(request, self.template_name, {
            'tenant': tenant,
            'staff_emails': staff_emails,
            'domains': domains,
        })

    def _sync_user(self, tenant, user, membership):
        from apps.tenants.services import AzureADService
        if not tenant.azure_group_id:
            membership.azure_sync_status = TenantMembership.SyncStatus.SKIPPED
            membership.save(update_fields=['azure_sync_status'])
            return True, None
        try:
            azure_svc = AzureADService()
            az_user = azure_svc.get_or_create_user(
                email=user.email,
                display_name=user.get_full_name() or user.email,
            )
            user.azure_object_id = az_user['id']
            user.save(update_fields=['azure_object_id'])
            azure_svc.add_user_to_group(
                group_id=tenant.azure_group_id,
                user_object_id=az_user['id'],
            )
            membership.azure_sync_status = TenantMembership.SyncStatus.SYNCED
            membership.azure_sync_at = timezone.now()
            membership.save(update_fields=['azure_sync_status', 'azure_sync_at'])
            return True, None
        except Exception as exc:
            membership.azure_sync_status = TenantMembership.SyncStatus.FAILED
            membership.save(update_fields=['azure_sync_status'])
            return False, str(exc)

    def post(self, request):
        tenant = request.user.admin_tenants.first()
        mode = request.POST.get('mode', 'custom')
        domains = list(tenant.email_domains.values_list('domain', flat=True))

        if mode == 'list':
            emails = request.POST.getlist('emails')
            if not emails:
                messages.error(request, 'Vui lòng chọn ít nhất một người dùng.')
                return redirect('admin_panel:user_create')

            from .models import TenantStaffEmail
            staff_map = {
                s['email']: s['staff_name']
                for s in TenantStaffEmail.objects.filter(tenant=tenant).values('email', 'staff_name')
            }
            added, skipped, sync_errors = 0, 0, []
            for email in emails:
                email = email.lower().strip()
                if User.objects.filter(email=email).exists():
                    skipped += 1
                    continue
                staff_name = staff_map.get(email, '')
                parts = staff_name.strip().split(' ') if staff_name else []
                user = User(
                    email=email,
                    username=email,
                    first_name=parts[0] if parts else '',
                    last_name=' '.join(parts[1:]) if len(parts) > 1 else '',
                    role=User.Role.USER,
                )
                user.set_unusable_password()
                user.save()
                membership = TenantMembership.objects.create(tenant=tenant, user=user)
                ok, err = self._sync_user(tenant, user, membership)
                added += 1
                if not ok:
                    sync_errors.append(f'{email}: {err}')

            if added:
                msg = f'{added} người dùng đã được thêm.'
                if skipped:
                    msg += f' {skipped} bỏ qua (đã tồn tại).'
                messages.success(request, msg)
            elif skipped:
                messages.warning(request, f'Tất cả {skipped} người dùng được chọn đã tồn tại.')
            if sync_errors:
                messages.warning(request, 'Azure sync thất bại cho: ' + ', '.join(sync_errors))
            return redirect('admin_panel:user_list')

        # mode == 'custom'
        email = request.POST.get('email', '').strip().lower()
        first_name = request.POST.get('first_name', '').strip()
        last_name = request.POST.get('last_name', '').strip()

        if not email:
            messages.error(request, 'Email là bắt buộc.')
            return redirect('admin_panel:user_create')

        if domains:
            domain = email.split('@')[-1] if '@' in email else ''
            if domain not in domains:
                allowed = ', '.join('@' + d for d in domains)
                messages.error(request, f'Domain "@{domain}" không được phép. Domain hợp lệ: {allowed}')
                return redirect('admin_panel:user_create')

        if User.objects.filter(email=email).exists():
            messages.error(request, f'Email "{email}" đã tồn tại.')
            return redirect('admin_panel:user_create')

        user = User(
            email=email,
            username=email,
            first_name=first_name,
            last_name=last_name,
            role=User.Role.USER,
        )
        user.set_unusable_password()
        user.save()
        membership = TenantMembership.objects.create(tenant=tenant, user=user)
        ok, err = self._sync_user(tenant, user, membership)
        if ok:
            if tenant.azure_group_id:
                messages.success(request, f"User '{user.email}' đã được thêm và đồng bộ Azure AD.")
            else:
                messages.success(request, f"User '{user.email}' đã được thêm.")
        else:
            messages.warning(request, f"User đã lưu nhưng Azure sync thất bại: {err}")
        return redirect('admin_panel:user_list')


class UserEditView(AdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'admin_panel/users/edit.html'

    def get(self, request, pk):
        tenant = request.user.admin_tenants.first()
        membership = get_object_or_404(TenantMembership, pk=pk, tenant=tenant)
        from apps.accounts.forms import AdminEditForm
        form = AdminEditForm(instance=membership.user)
        return render(request, self.template_name, {'form': form, 'membership': membership})

    def post(self, request, pk):
        tenant = request.user.admin_tenants.first()
        membership = get_object_or_404(TenantMembership, pk=pk, tenant=tenant)
        from apps.accounts.forms import AdminEditForm
        form = AdminEditForm(request.POST, instance=membership.user)
        if form.is_valid():
            form.save()
            messages.success(request, 'User updated.')
            return redirect('admin_panel:user_list')
        return render(request, self.template_name, {'form': form, 'membership': membership})


class UserDeleteView(AdminRequiredMixin, LoginRequiredMixin, View):
    def post(self, request, pk):
        tenant = request.user.admin_tenants.first()
        membership = get_object_or_404(TenantMembership, pk=pk, tenant=tenant)
        user = membership.user
        email = user.email

        # Remove from Azure AD group
        if tenant.azure_group_id and user.azure_object_id:
            try:
                from apps.tenants.services import AzureADService
                AzureADService().remove_user_from_group(
                    group_id=tenant.azure_group_id,
                    user_object_id=user.azure_object_id,
                )
            except Exception as exc:
                messages.warning(request, f'Azure group removal failed: {exc}')

        user.delete()
        messages.success(request, f"User '{email}' removed.")
        return redirect('admin_panel:user_list')


class TenantReportListView(AdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'admin_panel/reports.html'

    def get(self, request):
        tenant = request.user.admin_tenants.first()
        assignments = (
            tenant.report_assignments
            .filter(is_active=True)
            .select_related('report', 'report__workspace')
            .order_by('report__display_name')
        )
        group_accesses = (
            GroupReportAccess.objects
            .filter(tenant=tenant)
            .select_related('group')
            .order_by('group__name')
        )
        ga_by_report = {}
        for ga in group_accesses:
            ga_by_report.setdefault(ga.report_id, []).append(ga)

        for a in assignments:
            a.group_accesses = ga_by_report.get(a.report_id, [])
        return render(request, self.template_name, {'tenant': tenant, 'assignments': assignments})


# ── Groups ────────────────────────────────────────────────────────────────────

class GroupListView(AdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'admin_panel/groups/list.html'

    def get(self, request):
        tenant = request.user.admin_tenants.first()
        groups = (
            UserGroup.objects
            .filter(tenant=tenant)
            .prefetch_related('members')
            .order_by('name')
        )
        return render(request, self.template_name, {'tenant': tenant, 'groups': groups})

    def post(self, request):
        tenant = request.user.admin_tenants.first()
        name = request.POST.get('name', '').strip()
        if not name:
            messages.error(request, 'Group name is required.')
            return redirect('admin_panel:group_list')
        if UserGroup.objects.filter(tenant=tenant, name=name).exists():
            messages.error(request, f'Group "{name}" already exists.')
            return redirect('admin_panel:group_list')
        UserGroup.objects.create(tenant=tenant, name=name, created_by=request.user)
        messages.success(request, f'Group "{name}" created.')
        return redirect('admin_panel:group_list')


class GroupDetailView(AdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'admin_panel/groups/detail.html'

    def get(self, request, pk):
        tenant = request.user.admin_tenants.first()
        group = get_object_or_404(UserGroup, pk=pk, tenant=tenant)
        member_ids = set(group.members.values_list('user_id', flat=True))
        all_memberships = (
            TenantMembership.objects
            .filter(tenant=tenant)
            .select_related('user')
            .order_by('user__email')
        )
        users = [
            {'membership': m, 'in_group': m.user_id in member_ids}
            for m in all_memberships
        ]
        # Report access tab
        assignments = (
            tenant.report_assignments
            .filter(is_active=True)
            .select_related('report', 'report__workspace')
            .order_by('report__display_name')
        )
        accesses = {
            ga.report_id: ga
            for ga in GroupReportAccess.objects.filter(group=group, tenant=tenant)
        }
        report_access = [
            {'assignment': a, 'access': accesses.get(a.report_id)}
            for a in assignments
        ]
        from django.conf import settings as s
        return render(request, self.template_name, {
            'tenant': tenant,
            'group': group,
            'users': users,
            'report_access': report_access,
            'azure_client_id': s.AZURE_CLIENT_ID,
            'azure_tenant_id': s.AZURE_TENANT_ID,
        })

    def post(self, request, pk):
        tenant = request.user.admin_tenants.first()
        group = get_object_or_404(UserGroup, pk=pk, tenant=tenant)
        checked_ids = set(int(v) for v in request.POST.getlist('user_ids'))
        all_member_ids = set(
            TenantMembership.objects.filter(tenant=tenant).values_list('user_id', flat=True)
        )
        # Sync membership
        UserGroupMembership.objects.filter(group=group).delete()
        for user_id in checked_ids:
            if user_id in all_member_ids:
                UserGroupMembership.objects.create(group=group, user_id=user_id)
        messages.success(request, f'Group "{group.name}" updated: {len(checked_ids)} member(s).')
        return redirect('admin_panel:group_detail', pk=pk)


class GroupDeleteView(AdminRequiredMixin, LoginRequiredMixin, View):
    def post(self, request, pk):
        tenant = request.user.admin_tenants.first()
        group = get_object_or_404(UserGroup, pk=pk, tenant=tenant)
        # Cleanup cloned reports in Power BI workspace
        for ga in GroupReportAccess.objects.filter(group=group):
            if ga.cloned_report_id and ga.cloned_workspace_id:
                try:
                    from apps.reports.services import PowerBIService
                    PowerBIService().delete_report(ga.cloned_workspace_id, ga.cloned_report_id)
                except Exception:
                    pass
        name = group.name
        group.delete()
        messages.success(request, f'Group "{name}" deleted.')
        return redirect('admin_panel:group_list')


# ── Group Report Access API ───────────────────────────────────────────────────

class ReportPagesView(AdminRequiredMixin, LoginRequiredMixin, View):
    """GET /portal/reports/<pk>/pages/ — sync & return pages as JSON."""
    def get(self, request, pk):
        tenant = request.user.admin_tenants.first()
        assignment = get_object_or_404(
            TenantReportAssignment, report_id=pk, tenant=tenant, is_active=True
        )
        report = assignment.report
        if not report.workspace:
            return JsonResponse({'error': 'Report has no workspace configured.'}, status=400)
        try:
            from apps.reports.services import PowerBIService
            PowerBIService().get_report_pages(report.workspace.workspace_id, report.report_id)
        except Exception as exc:
            return JsonResponse({'error': str(exc)}, status=500)
        pages = list(
            PowerBIReportPage.objects
            .filter(report=report)
            .order_by('order')
            .values('page_name', 'display_name', 'order')
        )
        return JsonResponse({'pages': pages})


class GroupAccessConfigView(AdminRequiredMixin, LoginRequiredMixin, View):
    """
    POST /portal/groups/<group_pk>/access/
    Body: {report_id, allowed_pages: [page_name, ...]}
    Clones the report, saves GroupReportAccess with status=processing.
    Returns: {access_id, cloned_report_id, edit_token, embed_url}
    """
    def post(self, request, group_pk):
        tenant = request.user.admin_tenants.first()
        group = get_object_or_404(UserGroup, pk=group_pk, tenant=tenant)
        try:
            data = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({'error': 'Invalid JSON'}, status=400)

        report_id = data.get('report_id')
        allowed_pages = data.get('allowed_pages', [])

        if not report_id or not allowed_pages:
            return JsonResponse({'error': 'report_id and allowed_pages are required.'}, status=400)

        assignment = get_object_or_404(
            TenantReportAssignment, report__id=report_id, tenant=tenant, is_active=True
        )
        report = assignment.report
        if not report.workspace:
            return JsonResponse({'error': 'Report has no workspace configured.'}, status=400)

        from apps.reports.services import PowerBIService
        pbi = PowerBIService()
        workspace_id = report.workspace.workspace_id

        # Delete old clone if exists
        existing = GroupReportAccess.objects.filter(
            group=group, report=report, tenant=tenant
        ).first()
        if existing and existing.cloned_report_id:
            try:
                pbi.delete_report(existing.cloned_workspace_id, existing.cloned_report_id)
            except Exception:
                pass

        try:
            import uuid as _uuid
            clone_name = f'[Group:{group.name}] {report.display_name}'
            # Unique name for saveAs — backend will find it by this name after JS saveAs
            save_as_name = f'[G:{group.name[:15]}] {report.display_name[:25]} {_uuid.uuid4().hex[:8]}'

            cloned = pbi.clone_report(workspace_id, report.report_id, clone_name, report.dataset_id)
            cloned_report_id = cloned['id']
            cloned_embed_url = cloned.get('embedUrl', '')

            edit_token_data = pbi.generate_edit_token(workspace_id, cloned_report_id)

            target_name = f'[{tenant.name} - {group.name}]_{report.display_name}'
            ga, _ = GroupReportAccess.objects.update_or_create(
                group=group, report=report, tenant=tenant,
                defaults={
                    'allowed_pages': allowed_pages,
                    'cloned_report_id': cloned_report_id,
                    'cloned_workspace_id': workspace_id,
                    'status': GroupReportAccess.Status.PROCESSING,
                    'target_report_name': target_name,
                    'folder_status': GroupReportAccess.FolderStatus.PENDING,
                    'folder_error': '',
                    'granted_by': request.user,
                },
            )

            # Fallback embed URL if API didn't return one
            if not cloned_embed_url:
                cloned_embed_url = (
                    f'https://app.powerbi.com/reportEmbed'
                    f'?reportId={cloned_report_id}&groupId={workspace_id}'
                )
            return JsonResponse({
                'access_id': ga.pk,
                'cloned_report_id': cloned_report_id,
                'cloned_workspace_id': workspace_id,
                'edit_token': edit_token_data['token'],
                'embed_url': cloned_embed_url,
                'allowed_pages': allowed_pages,
                'save_as_name': save_as_name,
            })
        except Exception as exc:
            return JsonResponse({'error': str(exc)}, status=500)


class GroupAccessReadyView(AdminRequiredMixin, LoginRequiredMixin, View):
    """
    POST /portal/groups/<group_pk>/access/<access_pk>/ready/
    Called by frontend after saveAs is complete.
    Body: {success, save_as_name}
    Finds the saveAs report in the workspace, updates cloned_report_id, deletes intermediate clone.
    """
    def post(self, request, group_pk, access_pk):
        import time
        tenant = request.user.admin_tenants.first()
        group = get_object_or_404(UserGroup, pk=group_pk, tenant=tenant)
        ga = get_object_or_404(GroupReportAccess, pk=access_pk, group=group, tenant=tenant)
        try:
            body = json.loads(request.body)
            success = body.get('success', False)
            save_as_name = body.get('save_as_name')
        except Exception:
            success = False
            save_as_name = None

        if not success:
            ga.status = GroupReportAccess.Status.FAILED
            ga.save(update_fields=['status'])
            return JsonResponse({'status': ga.status})

        if save_as_name:
            # Find the newly saveAs'd report in the workspace (retry — PBI API may lag)
            from apps.reports.services import PowerBIService
            pbi = PowerBIService()
            new_report = None
            for _ in range(6):
                try:
                    reports = pbi.list_reports(ga.cloned_workspace_id)
                    new_report = next((r for r in reports if r['name'] == save_as_name), None)
                except Exception:
                    pass
                if new_report:
                    break
                time.sleep(2)

            if new_report:
                old_clone_id = ga.cloned_report_id
                ga.cloned_report_id = new_report['id']
                ga.status = GroupReportAccess.Status.READY
                ga.save(update_fields=['cloned_report_id', 'status'])
                # Delete the intermediate clone (the one we embedded for edit)
                try:
                    pbi.delete_report(ga.cloned_workspace_id, old_clone_id)
                except Exception:
                    pass
                # Rename + move to tenant/group folder (silent fail — report is still accessible)
                _rename_and_move_ga(ga, tenant, group)
                return JsonResponse({'status': ga.status, 'folder_status': ga.folder_status})
            else:
                ga.status = GroupReportAccess.Status.FAILED
                ga.save(update_fields=['status'])
                return JsonResponse({'status': ga.status, 'error': 'saveAs report not found in workspace'}, status=500)

        # Fallback: no save_as_name (shouldn't happen in normal flow)
        ga.status = GroupReportAccess.Status.READY
        ga.save(update_fields=['status'])
        return JsonResponse({'status': ga.status})


class GroupAccessDeleteView(AdminRequiredMixin, LoginRequiredMixin, View):
    """
    POST /portal/groups/<group_pk>/access/<access_pk>/delete/
    Remove group report access + delete cloned report from workspace.
    """
    def post(self, request, group_pk, access_pk):
        tenant = request.user.admin_tenants.first()
        group = get_object_or_404(UserGroup, pk=group_pk, tenant=tenant)
        ga = get_object_or_404(GroupReportAccess, pk=access_pk, group=group, tenant=tenant)
        if ga.cloned_report_id:
            try:
                from apps.reports.services import PowerBIService
                PowerBIService().delete_report(ga.cloned_workspace_id, ga.cloned_report_id)
            except Exception:
                pass
        ga.delete()
        return JsonResponse({'ok': True})
