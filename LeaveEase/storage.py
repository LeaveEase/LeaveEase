"""
LeaveEase/storage.py
====================
Private Supabase Storage backend and shared Django FileField response helpers.

Allows LeaveEase to store and serve sensitive student photographs and leave proof
documents from a private Supabase Storage bucket in serverless production (Vercel),
while transparently supporting local FileSystemStorage in development and tests.
"""

import json
import logging
import mimetypes
import os
import posixpath
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.http import FileResponse, Http404
from django.utils.deconstruct import deconstructible

logger = logging.getLogger(__name__)


def _normalize_storage_name(name: str) -> str:
    return (name or '').replace('\\', '/').lstrip('/')


def _resolve_supabase_url() -> str:
    explicit = os.environ.get('SUPABASE_URL', '').strip().rstrip('/')
    if explicit:
        return explicit
    # Derive https://<project-ref>.supabase.co automatically from Supabase Pooler user postgres.<ref>
    db_url = os.environ.get('DATABASE_URL', '').strip()
    if 'pooler.supabase.com' in db_url and 'postgres.' in db_url:
        try:
            after_scheme = db_url.split('://', 1)[1]
            user_part = after_scheme.split(':', 1)[0]
            if user_part.startswith('postgres.'):
                project_ref = user_part.split('.', 1)[1]
                if project_ref:
                    return f'https://{project_ref}.supabase.co'
        except Exception:
            pass
    return ''


def _resolve_supabase_key() -> str:
    for var_name in (
        'SUPABASE_SERVICE_ROLE_KEY',
        'SUPABASE_SECRET_KEY',
        'SUPABASE_SERVICE_KEY',
        'SUPABASE_KEY',
    ):
        val = os.environ.get(var_name, '').strip().strip('"').strip("'")
        if val:
            return val
    return ''


def _resolve_supabase_bucket() -> str:
    return os.environ.get('SUPABASE_STORAGE_BUCKET', 'leaveease-media').strip() or 'leaveease-media'


@deconstructible
class SupabaseStorage(Storage):
    """
    Zero-dependency Django Storage backend backed by Supabase Storage REST API.
    All objects stay in a private bucket accessible only via backend service credentials
    and protected Django view endpoints.
    """

    def __init__(self, supabase_url=None, service_key=None, bucket=None):
        self.supabase_url = (supabase_url or _resolve_supabase_url()).rstrip('/')
        self.service_key = service_key or _resolve_supabase_key()
        self.bucket = bucket or _resolve_supabase_bucket()
        self._bucket_checked = False

    def _auth_headers(self, extra=None):
        # Supabase new opaque secret keys (`sb_secret_...`) are NOT JWTs and must be
        # passed via `apikey` only; legacy JWT service_role keys (`eyJ...`) accept Bearer too.
        headers = {
            'apikey': self.service_key,
        }
        if self.service_key.count('.') == 2:
            headers['Authorization'] = f'Bearer {self.service_key}'
        if extra:
            headers.update(extra)
        return headers

    def _object_url(self, name: str) -> str:
        clean = _normalize_storage_name(name)
        return f'{self.supabase_url}/storage/v1/object/{quote(self.bucket)}/{quote(clean, safe="/")}'

    def ensure_private_bucket(self) -> None:
        if self._bucket_checked:
            return
        url = f'{self.supabase_url}/storage/v1/bucket'
        payload = json.dumps({'id': self.bucket, 'name': self.bucket, 'public': False}).encode('utf-8')
        req = Request(
            url,
            data=payload,
            headers=self._auth_headers({'Content-Type': 'application/json'}),
            method='POST',
        )
        try:
            with urlopen(req, timeout=15):
                pass
        except HTTPError as exc:
            # 409 Conflict / already exists is expected once created
            if exc.code not in (400, 409):
                raise
        self._bucket_checked = True

    def _open(self, name, mode='rb'):
        req = Request(self._object_url(name), headers=self._auth_headers(), method='GET')
        try:
            with urlopen(req, timeout=20) as resp:
                data = resp.read()
        except HTTPError as exc:
            err_body = exc.read().decode('utf-8', errors='replace')
            logger.error(
                "Supabase Storage GET %s failed (%d): %s",
                self._object_url(name),
                exc.code,
                err_body,
            )
            if exc.code in (400, 404):
                raise FileNotFoundError(f'Object not found in Supabase Storage: {name}') from exc
            raise
        except URLError as exc:
            logger.error("Supabase Storage network error for %s: %s", name, exc.reason)
            raise
        return ContentFile(data, name=posixpath.basename(_normalize_storage_name(name)))

    def _save(self, name, content):
        clean_name = _normalize_storage_name(name)
        if hasattr(content, 'seek'):
            try:
                content.seek(0)
            except Exception:
                pass
        raw_bytes = content.read()
        mime_type, _ = mimetypes.guess_type(clean_name)
        headers = self._auth_headers({
            'Content-Type': mime_type or 'application/octet-stream',
            'x-upsert': 'true',
        })

        for attempt in range(2):
            req = Request(self._object_url(clean_name), data=raw_bytes, headers=headers, method='POST')
            try:
                with urlopen(req, timeout=30):
                    return clean_name
            except HTTPError as exc:
                err_body = exc.read().decode('utf-8', errors='ignore')
                if attempt == 0 and exc.code in (400, 404) and 'bucket' in err_body.lower():
                    self.ensure_private_bucket()
                    continue
                raise RuntimeError(
                    f'Supabase Storage upload failed ({exc.code}) for {clean_name}: {err_body}'
                ) from exc
        return clean_name

    def exists(self, name):
        clean_name = _normalize_storage_name(name)
        if not clean_name:
            return False
        req = Request(self._object_url(clean_name), headers=self._auth_headers(), method='HEAD')
        try:
            with urlopen(req, timeout=10) as resp:
                return 200 <= resp.status < 300
        except HTTPError as exc:
            if exc.code in (400, 404):
                return False
            raise

    def delete(self, name):
        clean_name = _normalize_storage_name(name)
        if not clean_name:
            return
        url = f'{self.supabase_url}/storage/v1/object/{quote(self.bucket)}'
        payload = json.dumps({'prefixes': [clean_name]}).encode('utf-8')
        req = Request(
            url,
            data=payload,
            headers=self._auth_headers({'Content-Type': 'application/json'}),
            method='DELETE',
        )
        try:
            with urlopen(req, timeout=15):
                pass
        except HTTPError as exc:
            if exc.code not in (400, 404):
                raise

    def size(self, name):
        clean_name = _normalize_storage_name(name)
        req = Request(self._object_url(clean_name), headers=self._auth_headers(), method='HEAD')
        with urlopen(req, timeout=10) as resp:
            return int(resp.headers.get('Content-Length', 0))

    def url(self, name):
        clean_name = _normalize_storage_name(name)
        media_url = getattr(settings, 'MEDIA_URL', '/media/') or '/media/'
        return f'{media_url.rstrip("/")}/{clean_name}'


def build_protected_file_response(
    field_file,
    *,
    default_mime: str,
    not_found_message: str,
    as_attachment: bool = False,
    filename: str | None = None,
    cache_max_age: int = 0,
) -> FileResponse:
    """
    Stream a Django FieldFile/ImageFieldFile through FileResponse using Django's active
    Storage API in a single open() call (avoids a duplicate HEAD round-trip).
    """
    if not field_file or not field_file.name:
        raise Http404(not_found_message)

    mime_type, _ = mimetypes.guess_type(field_file.name)
    try:
        file_handle = field_file.open('rb')
    except (FileNotFoundError, OSError) as exc:
        raise Http404(not_found_message) from exc

    kwargs = {'content_type': mime_type or default_mime}
    if filename is not None:
        kwargs['as_attachment'] = as_attachment
        kwargs['filename'] = filename
    response = FileResponse(file_handle, **kwargs)
    if cache_max_age > 0:
        response['Cache-Control'] = f'private, max-age={cache_max_age}'
    return response
