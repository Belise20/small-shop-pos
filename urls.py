"""
URL configuration for backend project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from pathlib import Path
from django.conf import settings
from django.contrib import admin
from django.http import FileResponse, Http404
from django.urls import include, path

def serve_frontend(request, filename='login.html'):
    file_path = Path(settings.BASE_DIR) / filename
    if not file_path.exists():
        raise Http404("Page not found")
    return FileResponse(open(file_path, 'rb'), content_type='text/html')

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/', include('pos.urls')),
    path('', serve_frontend, {'filename': 'login.html'}),
    path('login.html', serve_frontend, {'filename': 'login.html'}),
    path('register.html', serve_frontend, {'filename': 'register.html'}),
    path('pos.html', serve_frontend, {'filename': 'pos.html'}),
]