from django.urls import path

from club.views import edit_project
from . import views
from .models import ProjectDetailImage, ProjectSpotlight

app_name = "projects"

urlpatterns = [
    path("", views.gallery, name="index"),
    path("mine/", views.gallery, {"mine": True}, name="mine"),
    path("notices/", views.notices, name="notices"),
    path("new/", edit_project, name="new"),
    path("new/preview/<str:mode>/", views.creation_preview, name="creation_preview"),
    path("<int:pk>/", views.detail, name="detail"),
    path("<int:pk>/cover/<slug:version>.webp", views.cover, name="cover"),
    path("<int:pk>/spotlight/<slug:version>.webp", views.uploaded_project_image,
         {"image_model": ProjectSpotlight}, name="spotlight_image"),
    path("<int:pk>/image/<slug:version>.webp", views.uploaded_project_image,
         {"image_model": ProjectDetailImage}, name="detail_image"),
    path("<int:pk>/cover/refresh/", views.refresh_cover, name="refresh_cover"),
    path("<int:pk>/edit/", edit_project, name="edit"),
    path("roles/<int:opening_id>/telegram/", views.telegram_draft, name="telegram_draft"),
    path("<int:pk>/team/add/", views.add_member, name="add_member"),
]
