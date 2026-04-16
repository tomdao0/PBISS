from django.urls import path
from . import views

app_name = 'reports'

urlpatterns = [
    path('', views.UserDashboardView.as_view(), name='dashboard'),
    path('<int:pk>/', views.ReportDetailView.as_view(), name='detail'),
    path('<int:pk>/token/', views.EmbedTokenView.as_view(), name='embed_token'),
    path('send-email/', views.SendEmailView.as_view(), name='send_email'),
]
