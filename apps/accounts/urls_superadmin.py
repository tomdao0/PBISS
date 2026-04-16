from django.urls import path
from . import views
from apps.reports import views as report_views

app_name = 'superadmin'

urlpatterns = [
    # Dashboard
    path('', views.SuperAdminDashboardView.as_view(), name='dashboard'),

    # Tenant management
    path('tenants/', views.TenantListView.as_view(), name='tenant_list'),
    path('tenants/create/', views.TenantCreateView.as_view(), name='tenant_create'),
    path('tenants/<int:pk>/edit/', views.TenantEditView.as_view(), name='tenant_edit'),
    path('tenants/<int:pk>/delete/', views.TenantDeleteView.as_view(), name='tenant_delete'),
    path('tenants/<int:pk>/assign-admin/', views.TenantAssignAdminView.as_view(), name='tenant_assign_admin'),
    path('tenants/<int:pk>/import-users/', views.TenantImportUsersView.as_view(), name='tenant_import_users'),

    # Workspace folder management (Fabric API)
    path('folders/', report_views.FolderListCreateView.as_view(), name='folder_list_create'),
    path('folders/<str:folder_id>/<str:action>/', report_views.FolderDetailView.as_view(), name='folder_detail'),

    # Pending folder moves
    path('reports/pending-moves/', report_views.PendingFolderMovesView.as_view(), name='pending_moves'),
    path('reports/pending-moves/<str:kind>/<int:pk>/retry/', report_views.FolderMoveRetryView.as_view(), name='folder_move_retry'),

    # Report management
    path('reports/', report_views.ReportListView.as_view(), name='report_list'),
    path('reports/sync/', report_views.ReportSyncView.as_view(), name='report_sync'),
    path('reports/<int:pk>/assign/', report_views.ReportAssignView.as_view(), name='report_assign'),
    path('reports/<int:pk>/unassign/<int:tenant_pk>/', report_views.ReportUnassignView.as_view(), name='report_unassign'),
    path('reports/matrix/', report_views.AssignmentMatrixView.as_view(), name='assignment_matrix'),
]
