from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.db import migrations

DEFAULT_ADMIN_USERNAME = 'pjadmin'
DEFAULT_ADMIN_PASSWORD = 'pjadmin'


def create_default_admin(apps, schema_editor):
    """Create the default first-access administrator.

    Existing accounts with the same username are left untouched so the
    migration never resets a password that has already been changed.
    """
    app_label, model_name = settings.AUTH_USER_MODEL.split('.')
    User = apps.get_model(app_label, model_name)
    UserProfile = apps.get_model('server', 'UserProfile')

    user, created = User.objects.get_or_create(
        username=DEFAULT_ADMIN_USERNAME,
        defaults={
            'password': make_password(DEFAULT_ADMIN_PASSWORD),
            'is_active': True,
            'is_staff': True,
            'is_superuser': True,
        },
    )
    if created:
        UserProfile.objects.get_or_create(user=user)


class Migration(migrations.Migration):
    dependencies = [
        ('server', '0013_alter_userprofile_options'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(create_default_admin, migrations.RunPython.noop),
    ]
