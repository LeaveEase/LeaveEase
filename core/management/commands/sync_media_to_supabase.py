"""
Sync existing local media/ files to the configured private Supabase Storage bucket
so legacy uploaded leave documents and profile photos are served on Vercel.
"""

from pathlib import Path

from django.conf import settings
from django.core.files.base import File
from django.core.management.base import BaseCommand, CommandError

from LeaveEase.storage import (
    SupabaseStorage,
    _resolve_supabase_key,
    _resolve_supabase_url,
)


class Command(BaseCommand):
    help = "Upload all existing local media files under MEDIA_ROOT to private Supabase Storage."

    def handle(self, *args, **options):
        url = _resolve_supabase_url()
        key = _resolve_supabase_key()
        if not url or not key:
            raise CommandError(
                "Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in .env before running this command."
            )

        local_root = Path(settings.BASE_DIR) / "media"
        if not local_root.exists():
            self.stdout.write(self.style.WARNING(f"Local media directory not found: {local_root}"))
            return

        storage = SupabaseStorage(supabase_url=url, service_key=key)
        storage.ensure_private_bucket()

        files = [p for p in local_root.rglob("*") if p.is_file()]
        if not files:
            self.stdout.write("No local media files to upload.")
            return

        uploaded = 0
        for path in sorted(files):
            rel_name = path.relative_to(local_root).as_posix()
            with path.open("rb") as fh:
                storage.save(rel_name, File(fh, name=rel_name))
            uploaded += 1
            self.stdout.write(f"Uploaded: {rel_name}")

        self.stdout.write(
            self.style.SUCCESS(
                f"Synced {uploaded} file(s) to private Supabase bucket '{storage.bucket}'."
            )
        )
