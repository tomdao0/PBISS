from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
from django.views.static import serve
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path('django-admin/', admin.site.urls),
    path('auth/', include('apps.accounts.urls')),
    path('superadmin/', include('apps.accounts.urls_superadmin')),
    path('portal/', include('apps.tenants.urls')),
    path('reports/', include('apps.reports.urls')),
    # MSAL popup redirect target — must be accessible without login
    path('static/msal_callback.html', serve, {
        'path': 'msal_callback.html',
        'document_root': settings.BASE_DIR / 'static',
    }),
    path('', RedirectView.as_view(url='/auth/login/', permanent=False)),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
