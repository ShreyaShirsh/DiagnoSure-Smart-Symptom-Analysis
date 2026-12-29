import os
from django.core.wsgi import get_wsgi_application
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "diagnosure.settings")
application = get_wsgi_application()

# On Vercel the SQLite file lives in /tmp and starts empty on a cold start
# (no database is committed to the repo), so create the tables on startup.
# Skipped when DATABASE_URL points at a real hosted database.
if os.environ.get("VERCEL") and not os.environ.get("DATABASE_URL"):
    from django.core.management import call_command
    call_command("migrate", interactive=False, verbosity=0)
