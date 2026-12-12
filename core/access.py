"""Resolve tenant and authority from the signed-in account on every request."""

from functools import wraps
from hashlib import sha256
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import DailyActivity, Membership, RequestWindow


def workspace(request):
    if hasattr(request, "_workspace"):
        return request._workspace
    user = request.user
    chosen = request.session.get("workspace")
    membership = None
    if chosen and chosen != user.pk:
        membership = (
            Membership.objects.select_related("owner")
            .filter(owner_id=chosen, member=user, owner__is_active=True)
            .first()
        )
        if not membership:
            request.session.pop("workspace", None)
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                raise PermissionDenied
    request.workspace_role = membership.role if membership else "owner"
    request._workspace = membership.owner if membership else user
    return request._workspace


def writable(request):
    owner = workspace(request)
    if request.method == "POST" and request.POST.get(
        "workspace_id", str(owner.pk)
    ) != str(owner.pk):
        raise PermissionDenied("Workspace changed. Refresh before saving.")
    return request.workspace_role in ("owner", "editor")


def write_access(view):
    @wraps(view)
    def check(request, *args, **kwargs):
        if request.method != "GET" and not writable(request):
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return check


def activity(field):
    if settings.TRACK_ACTIVITY:
        row, _ = DailyActivity.objects.get_or_create(day=timezone.localdate())
        DailyActivity.objects.filter(pk=row.pk).update(**{field: F(field) + 1})


@transaction.atomic
def within_limit(scope, identity, maximum, seconds=3600):
    digest = sha256(f"{settings.SECRET_KEY}:{scope}:{identity}".encode()).hexdigest()
    window, _ = RequestWindow.objects.select_for_update().get_or_create(key=digest)
    now = timezone.now()
    if window.started <= now - timedelta(seconds=seconds):
        window.started, window.count = now, 0
    if window.count >= maximum:
        return False
    window.count += 1
    window.save(update_fields=["count", "started"])
    return True
