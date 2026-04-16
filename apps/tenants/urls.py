from django.urls import path
from . import views

app_name = 'admin_panel'

urlpatterns = [
    path('', views.AdminDashboardView.as_view(), name='dashboard'),
    path('users/', views.UserListView.as_view(), name='user_list'),
    path('users/create/', views.UserCreateView.as_view(), name='user_create'),
    path('users/<int:pk>/edit/', views.UserEditView.as_view(), name='user_edit'),
    path('users/<int:pk>/delete/', views.UserDeleteView.as_view(), name='user_delete'),
    path('reports/', views.TenantReportListView.as_view(), name='report_list'),
    path('groups/', views.GroupListView.as_view(), name='group_list'),
    path('groups/<int:pk>/', views.GroupDetailView.as_view(), name='group_detail'),
    path('groups/<int:pk>/delete/', views.GroupDeleteView.as_view(), name='group_delete'),
    path('groups/<int:group_pk>/access/', views.GroupAccessConfigView.as_view(), name='group_access_config'),
    path('groups/<int:group_pk>/access/<int:access_pk>/ready/', views.GroupAccessReadyView.as_view(), name='group_access_ready'),
    path('groups/<int:group_pk>/access/<int:access_pk>/delete/', views.GroupAccessDeleteView.as_view(), name='group_access_delete'),
    path('reports/<int:pk>/pages/', views.ReportPagesView.as_view(), name='report_pages'),
]
