from functools import partial, wraps

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache

from .models import Membership
from .thumbnails import image_errors_uncached


def member_only(view=None, *, image=False):
    """Resolve the active club member before rendering private content or a 304."""
    if view is None:
        return partial(member_only, image=image)

    @login_required
    @wraps(view)
    def guarded(request, *args, **kwargs):
        member = Membership.objects.filter(user=request.user, is_active=True, user__is_active=True).first()
        if member is None:
            return render(request, "entrance.html", {"denied": True}, status=403)
        request.club_member = member
        return view(request, member, *args, **kwargs)

    return image_errors_uncached(guarded) if image else never_cache(guarded)
