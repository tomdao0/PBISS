import json
import re
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import redirect, render, get_object_or_404
from django.contrib import messages
from django.views import View
from django.http import JsonResponse
from django.utils.dateparse import parse_datetime
from django.core.mail import send_mail, BadHeaderError
from django.conf import settings as django_settings

from apps.accounts.decorators import SuperAdminRequiredMixin, RoleRequiredMixin
from .models import (
    PowerBIReport, PowerBIWorkspace, TenantReportAssignment,
    EmbedTokenLog, GroupReportAccess,
)
from .forms import SyncReportsForm, ReportAssignForm


def _get_group_access(user, report, tenant):
    """
    Return the first GroupReportAccess (status=ready) for this user via any of their groups,
    or None if not found.
    """
    from apps.tenants.models import UserGroupMembership
    group_ids = UserGroupMembership.objects.filter(
        user=user, group__tenant=tenant
    ).values_list('group_id', flat=True)
    return GroupReportAccess.objects.filter(
        group_id__in=group_ids,
        report=report,
        tenant=tenant,
        status=GroupReportAccess.Status.READY,
    ).select_related('report__workspace', 'group').first()


def _get_all_group_accesses(user, report, tenant):
    """
    Return all GroupReportAccess (status=ready) for this user via any of their groups.
    """
    from apps.tenants.models import UserGroupMembership
    group_ids = UserGroupMembership.objects.filter(
        user=user, group__tenant=tenant
    ).values_list('group_id', flat=True)
    return list(GroupReportAccess.objects.filter(
        group_id__in=group_ids,
        report=report,
        tenant=tenant,
        status=GroupReportAccess.Status.READY,
    ).select_related('report__workspace', 'group').order_by('group__name'))


# ── SuperAdmin: Report Management ────────────────────────────────────────────

class ReportListView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'superadmin/reports/list.html'

    def get(self, request):
        reports = (
            PowerBIReport.objects
            .select_related('workspace', 'created_by')
            .filter(is_active=True)
            .order_by('workspace__display_name', 'display_name')
        )
        workspaces = PowerBIWorkspace.objects.filter(is_active=True)
        return render(request, self.template_name, {
            'reports': reports,
            'workspaces': workspaces,
            'sync_form': SyncReportsForm(initial={'workspace_id': ''}),
        })


class ReportSyncView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    def post(self, request):
        form = SyncReportsForm(request.POST)
        if not form.is_valid():
            messages.error(request, 'Invalid workspace ID.')
            return redirect('superadmin:report_list')

        workspace_id = form.cleaned_data['workspace_id']
        try:
            from .services import PowerBIService
            count = PowerBIService().sync_workspace_reports(workspace_id)
            messages.success(request, f'Synced {count} reports from workspace.')
        except Exception as exc:
            messages.error(request, f'Sync failed: {exc}')
        return redirect('superadmin:report_list')


class ReportAssignView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'superadmin/reports/assign.html'

    def get(self, request, pk):
        report = get_object_or_404(PowerBIReport, pk=pk, is_active=True)
        existing = TenantReportAssignment.objects.filter(report=report).select_related('tenant')
        form = ReportAssignForm()
        return render(request, self.template_name, {
            'report': report,
            'form': form,
            'existing_assignments': existing,
        })

    def post(self, request, pk):
        report = get_object_or_404(PowerBIReport, pk=pk, is_active=True)
        form = ReportAssignForm(request.POST)
        if not form.is_valid():
            existing = TenantReportAssignment.objects.filter(report=report).select_related('tenant')
            return render(request, self.template_name, {
                'report': report,
                'form': form,
                'existing_assignments': existing,
            })

        assignment, created = TenantReportAssignment.objects.update_or_create(
            tenant=form.cleaned_data['tenant'],
            report=report,
            defaults={
                'rls_role': form.cleaned_data.get('rls_role', ''),
                'rls_username': form.cleaned_data.get('rls_username', ''),
                'is_active': form.cleaned_data.get('is_active', True),
                'assigned_by': request.user,
            },
        )
        verb = 'assigned' if created else 'updated'
        messages.success(request, f"Report '{report.display_name}' {verb} to '{assignment.tenant.name}'.")
        # Move original report into tenant folder (silent fail)
        _move_assignment_report(assignment)
        if assignment.folder_status == 'failed':
            messages.warning(request, f"Report moved to tenant but folder move failed: {assignment.folder_error}")
        return redirect('superadmin:report_assign', pk=pk)


class ReportUnassignView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    def post(self, request, pk, tenant_pk):
        assignment = get_object_or_404(TenantReportAssignment, report_id=pk, tenant_id=tenant_pk)
        assignment.delete()
        messages.success(request, 'Assignment removed.')
        return redirect('superadmin:report_assign', pk=pk)


class AssignmentMatrixView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    template_name = 'superadmin/reports/matrix.html'

    def get(self, request):
        from apps.tenants.models import Tenant
        tenants = Tenant.objects.filter(is_active=True).prefetch_related('report_assignments__report')
        reports = PowerBIReport.objects.filter(is_active=True).order_by('display_name')

        # Build matrix: {tenant_id: {report_id: assignment}}
        matrix = {}
        for tenant in tenants:
            matrix[tenant.pk] = {a.report_id: a for a in tenant.report_assignments.all()}

        return render(request, self.template_name, {
            'tenants': tenants,
            'reports': reports,
            'matrix': matrix,
        })


# ── User: View Embedded Reports ───────────────────────────────────────────────

class UserDashboardView(LoginRequiredMixin, View):
    template_name = 'user_panel/dashboard.html'

    def get(self, request):
        user = request.user
        if user.is_superadmin():
            return redirect('superadmin:dashboard')
        if user.is_admin():
            return redirect('admin_panel:dashboard')

        membership = user.memberships.select_related('tenant').first()
        if not membership:
            return render(request, self.template_name, {'reports': [], 'tenant': None})

        tenant = membership.tenant
        assignments = (
            TenantReportAssignment.objects
            .filter(tenant=tenant, is_active=True)
            .select_related('report', 'report__workspace')
            .order_by('report__display_name')
        )
        # User sees a report only if they belong to a group assigned to it
        report_cards = []
        for a in assignments:
            report = a.report
            gas = _get_all_group_accesses(user, report, tenant)
            for ga in gas:
                report_cards.append({
                    'report': report,
                    'group_access': ga,
                    'label': f"{report.display_name} — {ga.group.name}",
                    'url': f"{report.pk}?group_clone={ga.cloned_report_id}",
                })
        return render(request, self.template_name, {
            'report_cards': report_cards,
            'tenant': tenant,
        })


class ReportDetailView(LoginRequiredMixin, View):
    template_name = 'user_panel/report_view.html'

    def _ctx(self, extra):
        """Merge Azure client ID (public) into every report view context."""
        from django.conf import settings as s
        return {**extra, 'azure_client_id': s.AZURE_CLIENT_ID, 'azure_tenant_id': s.AZURE_TENANT_ID}

    def get(self, request, pk):
        report = get_object_or_404(PowerBIReport, pk=pk, is_active=True)
        user = request.user

        # SuperAdmin can view any report
        if user.is_superadmin():
            return render(request, self.template_name,
                          self._ctx({'report': report, 'is_preview': True}))

        # Admin can view reports assigned to their tenant
        if user.is_admin():
            tenant = user.admin_tenants.first()
            if not tenant:
                messages.error(request, 'No tenant configured for your account.')
                return redirect('admin_panel:dashboard')
            get_object_or_404(TenantReportAssignment, tenant=tenant, report=report, is_active=True)
            group_accesses = list(
                GroupReportAccess.objects
                .filter(report=report, tenant=tenant, status=GroupReportAccess.Status.READY)
                .select_related('group')
                .order_by('group__name')
            )
            group_clone_id = request.GET.get('group_clone')
            active_ga = None
            embed_report = report
            if group_clone_id:
                active_ga = next((ga for ga in group_accesses if ga.cloned_report_id == group_clone_id), None)
                if active_ga:
                    embed_report = PowerBIReport(
                        report_id=active_ga.cloned_report_id,
                        dataset_id=report.dataset_id,
                        workspace=report.workspace,
                        display_name=report.display_name,
                        embed_url=report.embed_url.replace(report.report_id, active_ga.cloned_report_id)
                                  if report.report_id in report.embed_url else report.embed_url,
                    )
            return render(request, self.template_name, self._ctx({
                'report': embed_report,
                'tenant': tenant,
                'token_report_pk': pk,
                'original_report': report,
                'group_accesses': group_accesses,
                'active_ga': active_ga,
            }))

        # Regular user
        membership = user.memberships.select_related('tenant').first()
        if not membership:
            messages.error(request, 'You are not assigned to any tenant.')
            return redirect('reports:dashboard')
        tenant = membership.tenant
        get_object_or_404(TenantReportAssignment, tenant=tenant, report=report, is_active=True)
        ga = _get_group_access(user, report, tenant)
        if not ga:
            messages.error(request, 'You do not have access to this report.')
            return redirect('reports:dashboard')
        embed_report = report
        if ga:
            # Substitute cloned report for embedding (same workspace)
            embed_report = PowerBIReport(
                report_id=ga.cloned_report_id,
                dataset_id=report.dataset_id,
                embed_url=report.embed_url.replace(report.report_id, ga.cloned_report_id)
                          if report.report_id in report.embed_url else report.embed_url,
                workspace=report.workspace,
                display_name=report.display_name,
            )
        return render(request, self.template_name,
                      self._ctx({'report': embed_report, 'tenant': tenant,
                                 'token_report_pk': pk}))


class EmbedTokenView(LoginRequiredMixin, View):
    """
    API endpoint: returns embed token JSON for Power BI JS SDK.
    """
    def get(self, request, pk):
        report = get_object_or_404(PowerBIReport, pk=pk, is_active=True)
        user = request.user

        # Determine tenant and assignment
        tenant = None
        assignment = None
        embed_report = report  # default; may be overridden by group clone below

        if user.is_superadmin():
            # SuperAdmin: generate token without RLS for preview
            tenant = None
        elif user.is_admin():
            tenant = user.admin_tenants.first()
            if not tenant:
                return JsonResponse({'error': 'Access denied.'}, status=403)
            assignment = TenantReportAssignment.objects.filter(
                tenant=tenant, report=report, is_active=True
            ).first()
            if not assignment:
                return JsonResponse({'error': 'Access denied.'}, status=403)
            group_clone_id = request.GET.get('group_clone')
            if group_clone_id:
                ga = GroupReportAccess.objects.filter(
                    report=report, tenant=tenant,
                    cloned_report_id=group_clone_id,
                    status=GroupReportAccess.Status.READY
                ).first()
                if ga:
                    embed_report = PowerBIReport(
                        report_id=ga.cloned_report_id,
                        dataset_id=report.dataset_id,
                        workspace=report.workspace,
                        embed_url=report.embed_url.replace(report.report_id, ga.cloned_report_id)
                                  if report.report_id in report.embed_url else report.embed_url,
                    )
        else:
            membership = user.memberships.select_related('tenant').first()
            if membership:
                tenant = membership.tenant
                assignment = get_object_or_404(
                    TenantReportAssignment, tenant=tenant, report=report, is_active=True
                )
                ga = _get_group_access(user, report, tenant)
                if not ga:
                    return JsonResponse({'error': 'Access denied.'}, status=403)
                if ga.cloned_report_id:
                    embed_report = PowerBIReport(
                        report_id=ga.cloned_report_id,
                        dataset_id=report.dataset_id,
                        workspace=report.workspace,
                        embed_url=report.embed_url.replace(report.report_id, ga.cloned_report_id)
                                  if report.report_id in report.embed_url else report.embed_url,
                    )
                else:
                    embed_report = report
            else:
                return JsonResponse({'error': 'Access denied.'}, status=403)

        if not embed_report.workspace:
            return JsonResponse({'error': 'Report workspace not configured.'}, status=400)

        try:
            from .services import PowerBIService
            pbi = PowerBIService()
            rls_role = assignment.rls_role if assignment else None
            rls_username = assignment.rls_username if assignment else None

            token_data = pbi.generate_embed_token(
                workspace_id=embed_report.workspace.workspace_id,
                report_id=embed_report.report_id,
                dataset_id=embed_report.dataset_id,
                rls_role=rls_role or None,
                rls_username=rls_username or user.email,
            )

            # Log token generation (always log original DB report, not in-memory clone)
            EmbedTokenLog.objects.create(
                user=user,
                report=report,
                tenant=tenant,
                token_id=token_data.get('tokenId', ''),
                expiration=parse_datetime(token_data['expiration']),
                ip_address=request.META.get('REMOTE_ADDR'),
            )

            return JsonResponse({
                'token': token_data['token'],
                'tokenId': token_data.get('tokenId', ''),
                'embedUrl': embed_report.embed_url,
                'reportId': embed_report.report_id,
                'expiry': token_data['expiration'],
            })
        except Exception as exc:
            return JsonResponse({'error': str(exc)}, status=500)


class SendEmailView(LoginRequiredMixin, View):
    """
    POST /reports/send-email/
    Body: { recipients: [{email, ...cols}], subject, body, emailColumn }
    Sends bulk emails using Django's email backend.
    """

    def post(self, request):
        try:
            data = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({'error': 'Invalid JSON'}, status=400)

        # Validate the user has access to the report they claim to be emailing from
        report_id = data.get('report_id')
        user = request.user
        if not user.is_superadmin():
            if not report_id:
                return JsonResponse({'error': 'Access denied.'}, status=403)
            try:
                report_obj = PowerBIReport.objects.get(pk=report_id, is_active=True)
            except PowerBIReport.DoesNotExist:
                return JsonResponse({'error': 'Access denied.'}, status=403)
            if user.is_admin():
                tenant = user.admin_tenants.first()
            else:
                membership = user.memberships.select_related('tenant').first()
                tenant = membership.tenant if membership else None
            if not tenant:
                return JsonResponse({'error': 'Access denied.'}, status=403)
            if not TenantReportAssignment.objects.filter(
                tenant=tenant, report=report_obj, is_active=True
            ).exists():
                return JsonResponse({'error': 'Access denied.'}, status=403)

        recipients = data.get('recipients', [])   # list of dicts {email, col1, col2, ...}
        subject = data.get('subject', '').strip()
        body_template = data.get('body', '').strip()
        email_column = data.get('emailColumn', 'email')

        if not recipients:
            return JsonResponse({'error': 'No recipients provided.'}, status=400)
        if not subject:
            return JsonResponse({'error': 'Subject is required.'}, status=400)
        if not body_template:
            return JsonResponse({'error': 'Email body is required.'}, status=400)

        EMAIL_RE = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]+$')

        sent = []
        failed = []

        for row in recipients:
            email = str(row.get(email_column, '')).strip()
            if not email or not EMAIL_RE.match(email):
                failed.append({'email': email or '(empty)', 'reason': 'Invalid email address'})
                continue

            # Replace {ColumnName} placeholders with row values
            personalized_body = body_template
            for col, val in row.items():
                personalized_body = personalized_body.replace(f'{{{col}}}', str(val))

            try:
                send_mail(
                    subject=subject,
                    message=personalized_body,
                    from_email=django_settings.DEFAULT_FROM_EMAIL,
                    recipient_list=[email],
                    fail_silently=False,
                )
                sent.append(email)
            except BadHeaderError:
                failed.append({'email': email, 'reason': 'Invalid header'})
            except Exception as exc:
                failed.append({'email': email, 'reason': str(exc)})

        return JsonResponse({
            'success': True,
            'sent': len(sent),
            'failed': failed,
            'sentList': sent,
        })


def _move_assignment_report(assignment: TenantReportAssignment) -> None:
    """
    Move the original report into the tenant's top-level folder.
    No rename — original reports keep their display name.
    Updates assignment.folder_status / folder_error and saves.
    """
    report = assignment.report
    tenant = assignment.tenant
    workspace_id = report.workspace.workspace_id if report.workspace else django_settings.PBI_WORKSPACE_ID
    if not workspace_id or not report.report_id:
        return
    try:
        from .services import FabricService
        fabric = FabricService()
        tenant_folder_id = tenant.pbi_folder_id
        if not tenant_folder_id:
            tenant_folder_id = fabric.ensure_folder(workspace_id, tenant.name)
            tenant.pbi_folder_id = tenant_folder_id
            tenant.save(update_fields=['pbi_folder_id'])
        fabric.move_item_to_folder(workspace_id, report.report_id, tenant_folder_id)
        assignment.folder_status = 'moved'
        assignment.folder_error = ''
        assignment.save(update_fields=['folder_status', 'folder_error'])
    except Exception as exc:
        assignment.folder_status = 'failed'
        assignment.folder_error = str(exc)
        assignment.save(update_fields=['folder_status', 'folder_error'])


# ── Pending Folder Moves (SuperAdmin) ────────────────────────────────────────

class PendingFolderMovesView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    """Lists failed folder moves for both GroupReportAccess and TenantReportAssignment."""
    template_name = 'superadmin/reports/pending_moves.html'

    def get(self, request):
        failed_group = (
            GroupReportAccess.objects
            .filter(folder_status=GroupReportAccess.FolderStatus.FAILED)
            .select_related('group__tenant', 'report')
            .order_by('-updated_at')
        )
        failed_assignment = (
            TenantReportAssignment.objects
            .filter(folder_status='failed')
            .select_related('tenant', 'report__workspace')
            .order_by('-assigned_at')
        )
        return render(request, self.template_name, {
            'failed_group': failed_group,
            'failed_assignment': failed_assignment,
        })


class FolderMoveRetryView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    """
    POST /superadmin/reports/pending-moves/group/<pk>/retry/
    POST /superadmin/reports/pending-moves/assignment/<pk>/retry/
    """

    def post(self, request, kind, pk):
        if kind == 'group':
            ga = get_object_or_404(
                GroupReportAccess.objects.select_related('group__tenant', 'report'),
                pk=pk,
            )
            tenant = ga.tenant
            group  = ga.group
            if not ga.target_report_name:
                ga.target_report_name = f'[{tenant.name} - {group.name}]_{ga.report.display_name}'
                ga.save(update_fields=['target_report_name'])
            from apps.tenants.views import _rename_and_move_ga
            _rename_and_move_ga(ga, tenant, group)
            return JsonResponse({'folder_status': ga.folder_status, 'folder_error': ga.folder_error})

        if kind == 'assignment':
            assignment = get_object_or_404(
                TenantReportAssignment.objects.select_related('tenant', 'report__workspace'),
                pk=pk,
            )
            _move_assignment_report(assignment)
            return JsonResponse({'folder_status': assignment.folder_status, 'folder_error': assignment.folder_error})

        return JsonResponse({'error': 'Unknown kind.'}, status=400)


# ── Workspace Folder Management (Fabric API — Preview) ───────────────────────

class FolderListCreateView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    """GET → list folders, POST → create folder in PBI_WORKSPACE_ID."""

    def _workspace(self):
        ws = django_settings.PBI_WORKSPACE_ID
        if not ws:
            raise ValueError('PBI_WORKSPACE_ID not configured.')
        return ws

    def get(self, request):
        try:
            from .services import FabricService
            folders = FabricService().list_folders(self._workspace())
            return JsonResponse({'folders': folders})
        except Exception as exc:
            return JsonResponse({'error': str(exc)}, status=500)

    def post(self, request):
        try:
            body = json.loads(request.body)
        except (json.JSONDecodeError, ValueError):
            return JsonResponse({'error': 'Invalid request body.'}, status=400)
        name = body.get('name', '').strip()
        parent_id = body.get('parent_folder_id', '').strip() or None
        if not name:
            return JsonResponse({'error': 'Folder name is required.'}, status=400)
        try:
            from .services import FabricService
            folder = FabricService().create_folder(self._workspace(), name, parent_id)
            return JsonResponse({'folder': folder})
        except Exception as exc:
            return JsonResponse({'error': str(exc)}, status=500)


class FolderDetailView(SuperAdminRequiredMixin, LoginRequiredMixin, View):
    """POST /superadmin/folders/<folder_id>/rename/ or .../delete/"""

    def _workspace(self):
        ws = django_settings.PBI_WORKSPACE_ID
        if not ws:
            raise ValueError('PBI_WORKSPACE_ID not configured.')
        return ws

    def post(self, request, folder_id, action):
        try:
            from .services import FabricService
            svc = FabricService()
            workspace_id = self._workspace()

            if action == 'rename':
                try:
                    body = json.loads(request.body)
                except (json.JSONDecodeError, ValueError):
                    return JsonResponse({'error': 'Invalid request body.'}, status=400)
                new_name = body.get('name', '').strip()
                if not new_name:
                    return JsonResponse({'error': 'New name is required.'}, status=400)
                folder = svc.rename_folder(workspace_id, folder_id, new_name)
                return JsonResponse({'folder': folder})

            if action == 'delete':
                svc.delete_folder(workspace_id, folder_id)
                return JsonResponse({'success': True})

            return JsonResponse({'error': 'Unknown action.'}, status=400)
        except ValueError as exc:
            return JsonResponse({'error': str(exc)}, status=400)
        except Exception as exc:
            return JsonResponse({'error': str(exc)}, status=500)

