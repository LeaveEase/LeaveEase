"""
WSGI config for LeaveEase project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/wsgi/
"""

import os
from pathlib import Path
from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'LeaveEase.settings')

application = get_wsgi_application()
app = application

# Resilient cold-start bootstrap only when explicitly enabled or running with ephemeral SQLite.
# Skipped on steady-state PostgreSQL deployments so cold Vercel workers boot without metadata locks.
_needs_bootstrap = (
    os.environ.get('RUN_WSGI_BOOTSTRAP') == '1'
    or (os.environ.get('VERCEL') == '1' and not os.environ.get('DATABASE_URL'))
)
if _needs_bootstrap:
    try:
        from django.core.management import call_command
        from django.db import connection

        existing_tables = connection.introspection.table_names()
        needs_migrate = 'accounts_user' not in existing_tables or 'accounts_department' not in existing_tables
        if needs_migrate:
            call_command('migrate', interactive=False)
        else:
            # Check quickly for any newly pushed unapplied migrations
            from django.db.migrations.executor import MigrationExecutor
            executor = MigrationExecutor(connection)
            if executor.migration_plan(executor.loader.graph.leaf_nodes()):
                call_command('migrate', interactive=False)

        from accounts.models import Department, User
        if not Department.objects.exists():
            Department.objects.create(name='Master of Computer Applications', code='MCA')

        su_username = (os.environ.get('DJANGO_SUPERUSER_USERNAME') or '').strip()
        su_email = (os.environ.get('DJANGO_SUPERUSER_EMAIL') or '').strip()
        su_password = (os.environ.get('DJANGO_SUPERUSER_PASSWORD') or '').strip()
        if su_username and su_password and not User.objects.filter(is_superuser=True).exists():
            User.objects.create_superuser(
                username=su_username,
                email=su_email,
                password=su_password,
                role=User.Role.HOD,
                is_password_set=True,
            )
    except Exception as _init_err:
        import sys
        sys.stderr.write(f"Vercel cold-start bootstrap note: {_init_err}\n")


