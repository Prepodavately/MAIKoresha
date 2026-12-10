from django.urls import path
from projects.editor import edit_project

from . import avatars, demo_views, recruiting, views

urlpatterns = [
    path("demo/maxim-sysoev/<slug:page>/", demo_views.graduate_showcase, name="graduate_showcase"),
    path("me/complete/", views.complete_profile, name="complete_profile"),
    path("me/avatar/", avatars.set_avatar, name="set_avatar"),
    path("avatars/<int:member_id>/", avatars.uploaded_avatar, name="uploaded_avatar"),
    path("avatars/<int:member_id>/<slug:version>.webp", avatars.avatar_thumbnail, name="avatar_thumbnail"),
    path("avatars/<int:member_id>/profile/<slug:version>.webp", avatars.avatar_thumbnail, {"size": 512}, name="profile_photo"),
    path("find/", views.directory, {"open_search": True}, name="find_people"),
    path("find/map-results/", recruiting.map_results, name="map_results"),
    path("find/companies/", recruiting.company_suggestions, name="company_suggestions"),
    path("find/suggest/", recruiting.suggest_skill, name="suggest_skill"),
    path("me/experience/new/", recruiting.edit_job, name="add_job"),
    path("me/experience/<int:pk>/", recruiting.edit_job, name="edit_job"),
    path("map/initial/", views.initial_sky, name="initial_sky"),
    path("map/stars/", views.star_page, name="star_page"),
    path("map/connections/", views.map_connections, name="map_connections"),
    path("map/connection-people/", views.connection_people, name="connection_people"),
    path("map/projects/", views.map_projects, name="map_projects"),
    path("map/cards/<int:pk>/", views.star_card, name="star_card"),
    path("", views.home, name="home"),
    path("people/", views.directory, name="directory"),
    path("people/<int:pk>/", views.person, name="person"),
    path("people/<int:pk>/projects/", views.person_projects, name="person_projects"),
    path("me/", views.edit_profile, name="edit_profile"),
    path("me/projects/new/", edit_project, name="add_project"),
    path("me/projects/<int:pk>/", edit_project, name="edit_project"),
]
