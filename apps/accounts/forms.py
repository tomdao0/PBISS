from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.utils.text import slugify
from .models import User


class LoginForm(AuthenticationForm):
    username = forms.EmailField(
        label='Email',
        widget=forms.EmailInput(attrs={
            'class': 'form-control form-control-lg',
            'placeholder': 'Email address',
            'autofocus': True,
        }),
    )
    password = forms.CharField(
        label='Password',
        widget=forms.PasswordInput(attrs={
            'class': 'form-control form-control-lg',
            'placeholder': 'Password',
        }),
    )



class AdminEditForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ['email', 'first_name', 'last_name', 'is_active']
        widgets = {
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'first_name': forms.TextInput(attrs={'class': 'form-control'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control'}),
        }


class TenantUserCreateForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ['email', 'first_name', 'last_name']
        widgets = {
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'first_name': forms.TextInput(attrs={'class': 'form-control'}),
            'last_name': forms.TextInput(attrs={'class': 'form-control'}),
        }


class TenantForm(forms.Form):
    name = forms.CharField(
        max_length=150,
        widget=forms.TextInput(attrs={'class': 'form-control'}),
        help_text='Unique name for this organization.',
    )
    logo = forms.ImageField(
        required=False,
        widget=forms.ClearableFileInput(attrs={'class': 'form-control'}),
    )
    email_domains = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'gmail.com, company.com'}),
        help_text='Comma-separated email domains (without @). Leave blank if unrestricted.',
    )
    azure_group_action = forms.ChoiceField(
        choices=[('create', 'Create new Azure AD Group'), ('assign', 'Assign existing Azure AD Group'), ('none', 'No Azure AD Group')],
        label='Azure AD Group',
        widget=forms.RadioSelect,
        initial='create',
    )
    azure_group_id = forms.CharField(
        max_length=36, required=False,
        label='Existing Group Object ID',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Azure AD Group Object ID'}),
    )

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('azure_group_action') == 'assign' and not cleaned_data.get('azure_group_id'):
            self.add_error('azure_group_id', 'Please provide the existing group Object ID.')
        return cleaned_data

    def get_domains(self):
        raw = self.cleaned_data.get('email_domains', '')
        return [d.strip().lstrip('@').lower() for d in raw.split(',') if d.strip()]


class TenantStep1Form(forms.Form):
    """Step 1 of tenant creation wizard: name, logo, source DB, email domains, Azure AD."""

    name = forms.CharField(
        max_length=150,
        widget=forms.TextInput(attrs={'class': 'form-control'}),
        help_text='Unique name for this organization.',
    )
    logo = forms.ImageField(
        required=False,
        widget=forms.ClearableFileInput(attrs={'class': 'form-control'}),
    )
    source_database = forms.ChoiceField(
        choices=[],
        widget=forms.Select(attrs={'class': 'form-select'}),
        label='Source Database',
        help_text='SQL Server database that contains STAFFEMAIL / STAFF tables.',
    )
    email_domains = forms.CharField(
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'gmail.com, company.com'}),
        help_text='Comma-separated email domains (without @). Used to filter staff emails.',
    )
    azure_group_action = forms.ChoiceField(
        choices=[
            ('create', 'Create new Azure AD Group'),
            ('assign', 'Assign existing Azure AD Group'),
            ('none', 'No Azure AD Group'),
        ],
        label='Azure AD Group',
        widget=forms.RadioSelect,
        initial='none',
    )
    azure_group_id = forms.CharField(
        max_length=36, required=False,
        label='Existing Group Object ID',
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Azure AD Group Object ID'}),
    )

    def __init__(self, *args, db_choices=None, **kwargs):
        super().__init__(*args, **kwargs)
        choices = [('', '— Select a database —')]
        if db_choices:
            choices += [(db, db) for db in db_choices]
        self.fields['source_database'].choices = choices

    def clean_source_database(self):
        val = self.cleaned_data.get('source_database', '')
        if not val:
            raise forms.ValidationError('Please select a source database.')
        return val

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('azure_group_action') == 'assign' and not cleaned_data.get('azure_group_id'):
            self.add_error('azure_group_id', 'Please provide the existing group Object ID.')
        return cleaned_data

    def get_domains(self):
        raw = self.cleaned_data.get('email_domains', '')
        return [d.strip().lstrip('@').lower() for d in raw.split(',') if d.strip()]


class TenantAssignAdminForm(forms.Form):
    admin = forms.ModelChoiceField(
        queryset=None,
        empty_label='— Select an admin —',
        widget=forms.Select(attrs={'class': 'form-select'}),
        label='Admin Account',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .models import User
        self.fields['admin'].queryset = User.objects.filter(
            role=User.Role.ADMIN,
        ).order_by('email')
