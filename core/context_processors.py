"""
Context processor to inject alert count into all templates.
"""
from django.conf import settings
from .access import workspace
from .models import RiskAlert


def alert_count(request):
    """Add unresolved alert count to template context."""
    if request.user.is_authenticated:
        owner = workspace(request)
        return {
            'public_preview': settings.PUBLIC_PREVIEW,
            'workspace_owner': owner,
            'can_write': request.workspace_role != 'viewer',
            'workspace_role': request.workspace_role,
            'unresolved_alert_count': RiskAlert.objects.filter(owner=owner, is_resolved=False).count()
        }
    return {'public_preview': settings.PUBLIC_PREVIEW}
