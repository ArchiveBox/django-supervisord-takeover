import os
from secrets import token_urlsafe

SECRET_KEY = token_urlsafe()
INSTALLED_APPS = ["django.contrib.contenttypes", "django_machine_process", "jobs"]
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
if "PGDATABASE" in os.environ:
    DATABASES = {"default": {"ENGINE": "django.db.backends.postgresql", "NAME": os.environ["PGDATABASE"]}}

# The test models have no migrations. Sync them together with their content types.
DATABASES["default"]["TEST"] = {"MIGRATE": False}
