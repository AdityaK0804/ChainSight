from datetime import timedelta

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import RequestWindow


class Command(BaseCommand):
    help = 'Remove expired sample workspaces and obsolete request counters.'

    def handle(self, **options):
        cutoff = timezone.now() - timedelta(days=1)
        expired = User.objects.filter(profile__is_demo=True, date_joined__lt=cutoff)
        while ids := list(expired.values_list('pk', flat=True)[:50]):
            expired.filter(pk__in=ids).delete()
        RequestWindow.objects.filter(started__lt=cutoff).delete()
