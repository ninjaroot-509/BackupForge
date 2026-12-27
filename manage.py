import secrets

from django.conf import settings
from django.core.management import execute_from_command_line

if __name__ == "__main__":
    settings.configure(
        INSTALLED_APPS=["forge"],
        DEFAULT_AUTO_FIELD="django.db.models.AutoField",
        SECRET_KEY=secrets.token_urlsafe(),
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
    )
    execute_from_command_line()
