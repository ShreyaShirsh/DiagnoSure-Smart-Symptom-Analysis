import os
from django.core.wsgi import get_wsgi_application
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "diagnosure.settings")
application = get_wsgi_application()

# On Vercel, create or update the tables on startup. Without DATABASE_URL the
# SQLite file lives in /tmp and starts empty on every cold start; with a hosted
# database (DATABASE_URL) this applies any new migrations and is a no-op
# otherwise. Either way there is no separate "migrate" step to remember.
if os.environ.get("VERCEL"):
    from django.core.management import call_command
    call_command("migrate", interactive=False, verbosity=0)
