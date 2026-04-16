from django import forms
from .models import TenantReportAssignment, PowerBIWorkspace


class SyncReportsForm(forms.Form):
    workspace_id = forms.CharField(
        max_length=36,
        label='Workspace ID',
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Power BI Workspace (Group) ID',
        }),
        help_text='The GUID of the Power BI workspace to sync reports from.',
    )


class ReportAssignForm(forms.ModelForm):
    class Meta:
        model = TenantReportAssignment
        fields = ['tenant', 'rls_role', 'rls_username', 'is_active']
        widgets = {
            'tenant': forms.Select(attrs={'class': 'form-select'}),
            'rls_role': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g. SalesRole (leave blank if no RLS)',
            }),
            'rls_username': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'e.g. user@domain.com or tenant name',
            }),
        }

    def __init__(self, *args, **kwargs):
        from apps.tenants.models import Tenant
        super().__init__(*args, **kwargs)
        self.fields['tenant'].queryset = Tenant.objects.filter(is_active=True).order_by('name')
