"""
Sync existing local media/ files into PostgreSQL StoredMediaFile so legacy uploaded
leave documents and profile photos persist permanently across local & Vercel environments.
"""

from pathlib import Path

from django.conf import settings
from django.core.files.base import File
from django.core.management.base import BaseCommand

from LeaveEase.storage import DatabaseStorage


class Command(BaseCommand):
    help = "Upload all existing local media files under BASE_DIR/media to PostgreSQL StoredMediaFile."

    def handle(self, *args, **options):
        local_root = Path(settings.BASE_DIR) / "media"
        if not local_root.exists():
            self.stdout.write(self.style.WARNING(f"Local media directory not found: {local_root}"))
            return

        storage = DatabaseStorage()
        files = [p for p in local_root.rglob("*") if p.is_file()]
        if not files:
            self.stdout.write("No local media files to sync.")
            return

        synced = 0
        for path in sorted(files):
            rel_name = path.relative_to(local_root).as_posix()
            with path.open("rb") as fh:
                # Preserve exact relative path so existing FileField/ImageField DB paths resolve verbatim
                storage._save(rel_name, File(fh, name=rel_name))
            synced += 1
            self.stdout.write(f"Synced to DB: {rel_name}")

        self.stdout.write(
            self.style.SUCCESS(f"Synced {synced} file(s) to PostgreSQL StoredMediaFile.")
        )
