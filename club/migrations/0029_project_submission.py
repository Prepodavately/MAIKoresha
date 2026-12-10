from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("club", "0028_merge_careers_and_projects")]

    operations = [
        migrations.AddField(
            model_name="project",
            name="submission_id",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddConstraint(
            model_name="project",
            constraint=models.UniqueConstraint(
                fields=("owner", "submission_id"),
                condition=models.Q(submission_id__isnull=False),
                name="one_project_per_submission",
            ),
        ),
    ]
