"""Temporary sample-only Vercel workspace. Never uses a configured customer database."""
from threading import Lock

from django.conf import settings
from django.core.management import call_command
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import reverse


class SampleOnly:
    def __init__(self, get_response):
        self.get_response = get_response
        self.ready = False
        self.lock = Lock()

    def __call__(self, request):
        if request.path.startswith(('/signup/', '/admin/', '/retrain/')) or (
            request.path.startswith('/accounts/') and request.path != '/accounts/logout/'
        ):
            return redirect('landing')
        if request.path == '/upload/' and request.method != 'GET':
            return HttpResponseForbidden('File uploads are disabled in this preview.')
        if not self.ready and (request.path != reverse('landing') or settings.SESSION_COOKIE_NAME in request.COOKIES):
            with self.lock:
                if not self.ready:
                    call_command('migrate', verbosity=0, interactive=False)
                    self.ready = True
        return self.get_response(request)
