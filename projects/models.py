from django.db import models

from club.models import Project, Skill


class ProjectCover(models.Model):
    project = models.OneToOneField(Project, on_delete=models.CASCADE, primary_key=True, related_name="cover")
    image = models.BinaryField()
    digest = models.CharField(max_length=64)


class ProjectSpotlight(models.Model):
    project = models.OneToOneField(Project, on_delete=models.CASCADE, primary_key=True, related_name="spotlight")
    image = models.BinaryField()
    digest = models.CharField(max_length=64)


class ProjectDetailImage(models.Model):
    project = models.OneToOneField(Project, on_delete=models.CASCADE, primary_key=True, related_name="detail_image")
    image = models.BinaryField()
    digest = models.CharField(max_length=64)


class TeamOpening(models.Model):
    project = models.ForeignKey(Project, related_name="openings", on_delete=models.CASCADE)
    role = models.CharField("Роль в команде", max_length=100)
    skills = models.ManyToManyField(Skill, verbose_name="Нужные навыки", blank=True)
    closed = models.BooleanField("Завершить набор на эту роль", default=False)
    created_at = models.DateTimeField(auto_now_add=True)
