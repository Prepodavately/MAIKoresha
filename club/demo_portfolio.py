"""Stable identifiers for the public-source graduate portfolio on the demo instance."""

from django.conf import settings

from .models import Profile


GRADUATE = "demo-alumni-maxsmile123"
STUDENT = "demo-roster-м8о-103б-26-вершков-савва"
COURSE = "Алгоритмы и структуры данных на C++"
ARCHIVE = "Spyware"
EXAMPLE = "Демо · Совместный учебный проект"
REPOSITORY = "https://github.com/Maxsmile123/Algorithms-And-DataStructure-Course"


def example_origin(params):
    """Only this named demo pair can be viewed from someone else's perspective."""
    if not (settings.DEMO_MODE and params.get("example") == "savva-maxim"
            and params.get("lens") == "connections" and params.get("mode") == "to"):
        return None
    pair = dict(Profile.objects.active().filter(member__user__username__in=(STUDENT, GRADUATE))
                .values_list("member__user__username", "pk"))
    if GRADUATE in pair and str(pair[GRADUATE]) == params.get("person"):
        return pair.get(STUDENT)
