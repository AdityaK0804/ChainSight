"""ChainSight URL configuration."""
from django.conf import settings
from django.contrib import admin
from django.urls import path, include
from django.views.static import serve

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('core.urls')),
    path('accounts/', include('allauth.urls')),
    path('api/', include('core.api_urls')),
]

if settings.DEBUG:
    urlpatterns.append(path('comparison/', serve, {
        'path': 'ChainSight.html',
        'document_root': settings.BASE_DIR / 'comparison',
    }, name='comparison'))
