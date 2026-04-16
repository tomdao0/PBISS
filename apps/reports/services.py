import msal
import requests
from django.conf import settings
from django.utils import timezone


class PowerBIService:
    """
    Wraps Power BI REST API calls.
    Uses service principal (client-credentials) flow.
    The service principal must be added to the Power BI workspace as Admin/Member.
    Also requires: Admin > Tenant settings > "Allow service principals to use Power BI APIs" enabled.
    """
    PBI_BASE = 'https://api.powerbi.com/v1.0/myorg'
    PBI_SCOPE = 'https://analysis.windows.net/powerbi/api/.default'

    def _get_token(self) -> str:
        if not all([settings.AZURE_TENANT_ID, settings.AZURE_CLIENT_ID, settings.AZURE_CLIENT_SECRET]):
            raise RuntimeError(
                'Azure AD credentials not configured. Set AZURE_TENANT_ID, '
                'AZURE_CLIENT_ID, AZURE_CLIENT_SECRET in .env'
            )
        app = msal.ConfidentialClientApplication(
            client_id=settings.AZURE_CLIENT_ID,
            client_credential=settings.AZURE_CLIENT_SECRET,
            authority=f'https://login.microsoftonline.com/{settings.AZURE_TENANT_ID}',
        )
        result = app.acquire_token_for_client(scopes=[self.PBI_SCOPE])
        if 'access_token' not in result:
            raise RuntimeError(
                f"MSAL PBI token error: {result.get('error_description', result.get('error'))}"
            )
        return result['access_token']

    def _headers(self) -> dict:
        return {'Authorization': f'Bearer {self._get_token()}'}

    def list_workspaces(self) -> list:
        resp = requests.get(f'{self.PBI_BASE}/groups', headers=self._headers())
        resp.raise_for_status()
        return resp.json().get('value', [])

    def list_reports(self, workspace_id: str) -> list:
        resp = requests.get(
            f'{self.PBI_BASE}/groups/{workspace_id}/reports',
            headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json().get('value', [])

    def get_report(self, workspace_id: str, report_id: str) -> dict:
        resp = requests.get(
            f'{self.PBI_BASE}/groups/{workspace_id}/reports/{report_id}',
            headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json()

    def generate_embed_token(
        self,
        workspace_id: str,
        report_id: str,
        dataset_id: str,
        rls_role: str | None = None,
        rls_username: str | None = None,
    ) -> dict:
        """
        Generate an embed token for a specific report.
        If RLS is configured, passes effectiveIdentity.
        Returns: {"token": "...", "tokenId": "...", "expiration": "..."}
        """
        payload = {'accessLevel': 'View'}

        if rls_role and rls_username and dataset_id:
            payload['identities'] = [{
                'username': rls_username,
                'roles': [rls_role],
                'datasets': [dataset_id],
            }]

        resp = requests.post(
            f'{self.PBI_BASE}/groups/{workspace_id}/reports/{report_id}/GenerateToken',
            json=payload,
            headers={**self._headers(), 'Content-Type': 'application/json'},
        )
        resp.raise_for_status()
        return resp.json()

    def get_report_pages(self, workspace_id: str, report_id: str) -> list:
        """Return pages of a report and upsert into PowerBIReportPage."""
        from apps.reports.models import PowerBIReport, PowerBIReportPage
        resp = requests.get(
            f'{self.PBI_BASE}/groups/{workspace_id}/reports/{report_id}/pages',
            headers=self._headers(),
        )
        resp.raise_for_status()
        pages = resp.json().get('value', [])
        report_obj = PowerBIReport.objects.get(report_id=report_id)
        for page in pages:
            PowerBIReportPage.objects.update_or_create(
                report=report_obj,
                page_name=page['name'],
                defaults={
                    'display_name': page.get('displayName', page['name']),
                    'order': page.get('order', 0),
                },
            )
        return pages

    def clone_report(self, workspace_id: str, report_id: str, new_name: str, dataset_id: str) -> dict:
        """Clone a report in the same workspace, sharing the same dataset."""
        payload = {
            'name': new_name,
            'targetWorkspaceId': workspace_id,
            'targetModelId': dataset_id,
        }
        resp = requests.post(
            f'{self.PBI_BASE}/groups/{workspace_id}/reports/{report_id}/Clone',
            json=payload,
            headers={**self._headers(), 'Content-Type': 'application/json'},
        )
        resp.raise_for_status()
        return resp.json()

    def delete_report(self, workspace_id: str, report_id: str) -> None:
        """Delete a report from a workspace (used for cleanup of old clones)."""
        resp = requests.delete(
            f'{self.PBI_BASE}/groups/{workspace_id}/reports/{report_id}',
            headers=self._headers(),
        )
        resp.raise_for_status()

    def generate_edit_token(self, workspace_id: str, report_id: str) -> dict:
        """Generate an embed token with Edit + SaveAs access for the cloned report."""
        payload = {'accessLevel': 'Edit', 'allowSaveAs': True}
        resp = requests.post(
            f'{self.PBI_BASE}/groups/{workspace_id}/reports/{report_id}/GenerateToken',
            json=payload,
            headers={**self._headers(), 'Content-Type': 'application/json'},
        )
        resp.raise_for_status()
        return resp.json()

    def sync_workspace_reports(self, workspace_id: str):
        """
        Sync reports from a Power BI workspace into the database.
        Called from the SuperAdmin 'Sync Reports' action.
        """
        from apps.reports.models import PowerBIReport, PowerBIWorkspace

        ws_data = None
        try:
            ws_resp = requests.get(
                f'{self.PBI_BASE}/groups/{workspace_id}',
                headers=self._headers(),
            )
            ws_resp.raise_for_status()
            ws_data = ws_resp.json()
        except Exception:
            pass

        ws_obj, _ = PowerBIWorkspace.objects.get_or_create(
            workspace_id=workspace_id,
            defaults={'display_name': ws_data.get('name', workspace_id) if ws_data else workspace_id},
        )
        if ws_data:
            ws_obj.display_name = ws_data.get('name', workspace_id)
            ws_obj.save(update_fields=['display_name'])

        reports = self.list_reports(workspace_id)
        synced = 0
        for r in reports:
            PowerBIReport.objects.update_or_create(
                report_id=r['id'],
                defaults={
                    'display_name': r['name'],
                    'embed_url': r.get('embedUrl', ''),
                    'dataset_id': r.get('datasetId', ''),
                    'workspace': ws_obj,
                    'is_active': True,
                },
            )
            synced += 1

        ws_obj.last_synced_at = timezone.now()
        ws_obj.save(update_fields=['last_synced_at'])
        return synced


class FabricService:
    """
    Wraps Microsoft Fabric REST API calls for workspace folder management.
    Uses the same service principal as PowerBIService but with Fabric scope.
    NOTE: Folder API is currently in Preview — may change without notice.
    Docs: https://learn.microsoft.com/en-us/rest/api/fabric/core/folders
    """
    FABRIC_BASE = 'https://api.fabric.microsoft.com/v1'
    FABRIC_SCOPE = 'https://api.fabric.microsoft.com/.default'

    def _get_token(self) -> str:
        if not all([settings.AZURE_TENANT_ID, settings.AZURE_CLIENT_ID, settings.AZURE_CLIENT_SECRET]):
            raise RuntimeError('Azure AD credentials not configured.')
        app = msal.ConfidentialClientApplication(
            client_id=settings.AZURE_CLIENT_ID,
            client_credential=settings.AZURE_CLIENT_SECRET,
            authority=f'https://login.microsoftonline.com/{settings.AZURE_TENANT_ID}',
        )
        result = app.acquire_token_for_client(scopes=[self.FABRIC_SCOPE])
        if 'access_token' not in result:
            raise RuntimeError(
                f"Fabric token error: {result.get('error_description', result.get('error'))}"
            )
        return result['access_token']

    def _headers(self) -> dict:
        return {
            'Authorization': f'Bearer {self._get_token()}',
            'Content-Type': 'application/json',
        }

    def list_folders(self, workspace_id: str) -> list:
        resp = requests.get(
            f'{self.FABRIC_BASE}/workspaces/{workspace_id}/folders',
            headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json().get('value', [])

    def create_folder(self, workspace_id: str, name: str, parent_folder_id: str | None = None) -> dict:
        payload: dict = {'displayName': name}
        if parent_folder_id:
            payload['parentFolderId'] = parent_folder_id
        resp = requests.post(
            f'{self.FABRIC_BASE}/workspaces/{workspace_id}/folders',
            json=payload,
            headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json()

    def rename_folder(self, workspace_id: str, folder_id: str, new_name: str) -> dict:
        resp = requests.patch(
            f'{self.FABRIC_BASE}/workspaces/{workspace_id}/folders/{folder_id}',
            json={'displayName': new_name},
            headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json()

    def delete_folder(self, workspace_id: str, folder_id: str) -> None:
        resp = requests.delete(
            f'{self.FABRIC_BASE}/workspaces/{workspace_id}/folders/{folder_id}',
            headers=self._headers(),
        )
        resp.raise_for_status()

    def ensure_folder(self, workspace_id: str, name: str, parent_folder_id: str | None = None) -> str:
        """
        Return the ID of an existing folder matching name + parent, or create it.
        Normalises None and '' so root-level folders compare correctly.
        """
        folders = self.list_folders(workspace_id)
        target_parent = parent_folder_id or ''
        for f in folders:
            if f.get('displayName') == name and (f.get('parentFolderId') or '') == target_parent:
                return f['id']
        folder = self.create_folder(workspace_id, name, parent_folder_id)
        return folder['id']

    def rename_item(self, workspace_id: str, item_id: str, new_name: str) -> None:
        """Rename a Fabric item (report, dataset, …) using the Items API."""
        resp = requests.patch(
            f'{self.FABRIC_BASE}/workspaces/{workspace_id}/items/{item_id}',
            json={'displayName': new_name},
            headers=self._headers(),
        )
        resp.raise_for_status()

    def move_item_to_folder(self, workspace_id: str, item_id: str, folder_id: str) -> None:
        """Move a Fabric item into a folder using the dedicated Move Item endpoint."""
        resp = requests.post(
            f'{self.FABRIC_BASE}/workspaces/{workspace_id}/items/{item_id}/move',
            json={'targetFolderId': folder_id},
            headers=self._headers(),
        )
        resp.raise_for_status()
