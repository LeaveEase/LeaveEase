"""
LeaveEase/test_settings.py
==========================
Settings override for running tests without a MySQL server.

Uses SQLite in-memory database for fast, isolated testing.
Uses an isolated temporary directory for MEDIA_ROOT so test uploads
never pollute the project's real media/ directory.

Usage:
    python manage.py test --settings=LeaveEase.test_settings
"""

import atexit
import shutil
import tempfile
from .settings import *  # noqa: F401, F403

# Override database to use SQLite in-memory for testing
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}

# Isolated temporary directory for file uploads during tests
STORAGES = {
    **STORAGES,
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
}
_TEST_MEDIA_ROOT = tempfile.mkdtemp(prefix='leaveease_test_media_')
MEDIA_ROOT = _TEST_MEDIA_ROOT


def _cleanup_test_media():
    shutil.rmtree(_TEST_MEDIA_ROOT, ignore_errors=True)


atexit.register(_cleanup_test_media)
