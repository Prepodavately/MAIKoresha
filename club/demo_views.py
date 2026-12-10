from django.conf import settings
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse

from projects.recruitment import published_projects
from .demo_portfolio import ARCHIVE, COURSE, GRADUATE
from .search import published_profiles
from .access import member_only


@member_only
def graduate_showcase(request, member, page):
    if not settings.DEMO_MODE:
        raise Http404
    graduate = get_object_or_404(published_profiles(), member__user__username=GRADUATE)
    if page == "profile":
        return redirect("person", graduate.pk)
    if page == "map":
        return redirect(reverse("home", query={"lens": "connections", "mode": "to", "type": "projects",
                        "person": graduate.pk, "distance": 1, "search": 0, "example": "savva-maxim"}))
    titles = {"course": COURSE, "archive": ARCHIVE}
    if page not in titles:
        raise Http404
    project = get_object_or_404(published_projects(), owner=graduate, title=titles[page])
    return redirect("projects:detail", project.pk)
