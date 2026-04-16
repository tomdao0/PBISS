import msal
import requests
from django.conf import settings


class AzureADService:
    """
    Wraps Microsoft Graph API calls for group and user management.
    Uses client-credentials flow (app-only token).
    """
    GRAPH_BASE = 'https://graph.microsoft.com/v1.0'

    def _get_token(self) -> str:
        if not all([settings.AZURE_TENANT_ID, settings.AZURE_CLIENT_ID, settings.AZURE_CLIENT_SECRET]):
            raise RuntimeError(
                'Azure AD credentials not configured. Set AZURE_TENANT_ID, '
                'AZURE_CLIENT_ID, and AZURE_CLIENT_SECRET in your .env file.'
            )
        app = msal.ConfidentialClientApplication(
            client_id=settings.AZURE_CLIENT_ID,
            client_credential=settings.AZURE_CLIENT_SECRET,
            authority=f'https://login.microsoftonline.com/{settings.AZURE_TENANT_ID}',
        )
        result = app.acquire_token_for_client(
            scopes=['https://graph.microsoft.com/.default']
        )
        if 'access_token' not in result:
            raise RuntimeError(
                f"MSAL token error: {result.get('error_description', result.get('error'))}"
            )
        return result['access_token']

    def _headers(self) -> dict:
        return {
            'Authorization': f'Bearer {self._get_token()}',
            'Content-Type': 'application/json',
        }

    def create_group(self, display_name: str, mail_nickname: str) -> dict:
        """Create a new security group in Azure AD."""
        payload = {
            'displayName': display_name,
            'mailNickname': mail_nickname,
            'mailEnabled': False,
            'securityEnabled': True,
            'groupTypes': [],
        }
        resp = requests.post(
            f'{self.GRAPH_BASE}/groups',
            json=payload, headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json()

    def get_group(self, group_id: str) -> dict:
        resp = requests.get(
            f'{self.GRAPH_BASE}/groups/{group_id}',
            headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json()

    def list_groups(self, search: str = '') -> list:
        """List all security groups, optionally filtering by display name."""
        params = {'$filter': "securityEnabled eq true", '$top': 100}
        if search:
            params['$search'] = f'"displayName:{search}"'
        resp = requests.get(
            f'{self.GRAPH_BASE}/groups',
            params=params, headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json().get('value', [])

    def invite_user(self, email: str, display_name: str) -> dict:
        """
        Invite an external user via Azure AD invitation API.
        Returns the invited user object with 'id' field.
        """
        payload = {
            'invitedUserEmailAddress': email,
            'invitedUserDisplayName': display_name,
            'inviteRedirectUrl': settings.SITE_URL,
            'sendInvitationMessage': True,
        }
        resp = requests.post(
            f'{self.GRAPH_BASE}/invitations',
            json=payload, headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json()['invitedUser']  # {'id': '<object_id>'}

    def get_or_create_user(self, email: str, display_name: str) -> dict:
        """Find existing user by email or invite them."""
        resp = requests.get(
            f'{self.GRAPH_BASE}/users',
            params={'$filter': f"mail eq '{email}' or userPrincipalName eq '{email}'"},
            headers=self._headers(),
        )
        resp.raise_for_status()
        users = resp.json().get('value', [])
        if users:
            return users[0]
        return self.invite_user(email, display_name)

    def add_user_to_group(self, group_id: str, user_object_id: str):
        """Add a user to a security group."""
        payload = {
            '@odata.id': f'{self.GRAPH_BASE}/directoryObjects/{user_object_id}'
        }
        resp = requests.post(
            f'{self.GRAPH_BASE}/groups/{group_id}/members/$ref',
            json=payload, headers=self._headers(),
        )
        # 204 = success, 400 with "already exists" is also fine
        if resp.status_code not in (204, 400):
            resp.raise_for_status()

    def remove_user_from_group(self, group_id: str, user_object_id: str):
        """Remove a user from a security group."""
        resp = requests.delete(
            f'{self.GRAPH_BASE}/groups/{group_id}/members/{user_object_id}/$ref',
            headers=self._headers(),
        )
        resp.raise_for_status()

    def list_group_members(self, group_id: str) -> list:
        resp = requests.get(
            f'{self.GRAPH_BASE}/groups/{group_id}/members',
            headers=self._headers(),
        )
        resp.raise_for_status()
        return resp.json().get('value', [])
