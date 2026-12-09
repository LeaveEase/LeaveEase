"""
LeaveEase/storage.py
====================
Persistent PostgreSQL-backed Django Storage backend (`DatabaseStorage`),
legacy Supabase Storage adapter (`SupabaseStorage`), and shared protected
FileField response helpers with ETag / private browser caching.

Why `DatabaseStorage`?
- Vercel serverless containers use an ephemeral `/tmp` filesystem that resets on
  container recycles (causing uploads that worked on day 1 to return 404 later).
- Using the already-configured Supabase PostgreSQL database (`DATABASE_URL`)
  keeps profile photos and leave documents persistent forever across restarts,
  unified between localhost and Vercel production, and independent of external
  object-storage env vars or `*.supabase.co` ISP DNS quirks.
"""

import hashlib
import json
import logging
import mimetypes
import os
import posixpath
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404, HttpResponse, HttpResponseNotModified
from django.utils.deconstruct import deconstructible
from django.utils.html import escape as html_escape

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
class DatabaseStorage(Storage):
    """
    Persistent Django Storage backend storing file bytes in PostgreSQL
    (`core.models.StoredMediaFile`), with transparent read fallback to local
    `MEDIA_ROOT` for any legacy files not yet migrated.
    """

    def _local_fallback_path(self, clean_name: str) -> Path | None:
        if not clean_name:
            return None
        media_root = getattr(settings, 'MEDIA_ROOT', None)
        if not media_root:
            return None
        try:
            root = Path(media_root).resolve()
            candidate = (root / clean_name).resolve()
            if os.path.commonpath([str(root), str(candidate)]) != str(root):
                return None
            if candidate.is_file():
                return candidate
        except OSError:
            return None
        return None

    def _open(self, name, mode='rb'):
        from core.models import StoredMediaFile

        clean_name = _normalize_storage_name(name)
        if not clean_name:
            raise FileNotFoundError('Empty storage file name.')

        raw = StoredMediaFile.objects.filter(name=clean_name).values_list('data', flat=True).first()
        if raw is not None:
            return ContentFile(bytes(raw), name=posixpath.basename(clean_name))

        local_path = self._local_fallback_path(clean_name)
        if local_path is not None:
            return ContentFile(local_path.read_bytes(), name=posixpath.basename(clean_name))

        raise FileNotFoundError(f'Stored media file not found: {clean_name}')

    def _save(self, name, content):
        from core.models import StoredMediaFile

        clean_name = _normalize_storage_name(name)
        if hasattr(content, 'seek'):
            try:
                content.seek(0)
            except Exception:
                pass
        raw_bytes = content.read()
        if isinstance(raw_bytes, str):
            raw_bytes = raw_bytes.encode('utf-8')
        elif isinstance(raw_bytes, memoryview):
            raw_bytes = raw_bytes.tobytes()

        mime_type, _ = mimetypes.guess_type(clean_name)
        digest = hashlib.sha256(raw_bytes).hexdigest()

        defaults = {
            'content_type': getattr(content, 'content_type', None) or mime_type or 'application/octet-stream',
            'size': len(raw_bytes),
            'sha256': digest,
            'data': raw_bytes,
        }
        try:
            with transaction.atomic():
                StoredMediaFile.objects.update_or_create(name=clean_name, defaults=defaults)
        except IntegrityError:
            StoredMediaFile.objects.filter(name=clean_name).update(**defaults)
        return clean_name

    def exists(self, name):
        from core.models import StoredMediaFile

        clean_name = _normalize_storage_name(name)
        if not clean_name:
            return False
        if StoredMediaFile.objects.filter(name=clean_name).exists():
            return True
        return self._local_fallback_path(clean_name) is not None

    def delete(self, name):
        from core.models import StoredMediaFile

        clean_name = _normalize_storage_name(name)
        if not clean_name:
            return
        StoredMediaFile.objects.filter(name=clean_name).delete()
        local_path = self._local_fallback_path(clean_name)
        if local_path is not None:
            try:
                local_path.unlink()
            except OSError:
                pass

    def size(self, name):
        from core.models import StoredMediaFile

        clean_name = _normalize_storage_name(name)
        sz = StoredMediaFile.objects.filter(name=clean_name).values_list('size', flat=True).first()
        if sz is not None:
            return int(sz)
        local_path = self._local_fallback_path(clean_name)
        if local_path is not None:
            return local_path.stat().st_size
        raise FileNotFoundError(f'Stored media file not found: {clean_name}')

    def url(self, name):
        clean_name = _normalize_storage_name(name)
        media_url = getattr(settings, 'MEDIA_URL', '/media/') or '/media/'
        return f'{media_url.rstrip("/")}/{clean_name}'


@deconstructible
class SupabaseStorage(Storage):
    """
    Zero-dependency Django Storage backend backed by Supabase Storage REST API.
    Retained for backwards compatibility when Supabase Storage is explicitly chosen.
    """

    def __init__(self, supabase_url=None, service_key=None, bucket=None):
        self.supabase_url = (supabase_url or _resolve_supabase_url()).rstrip('/')
        self.service_key = service_key or _resolve_supabase_key()
        self.bucket = bucket or _resolve_supabase_bucket()
        self._bucket_checked = False

    def _auth_headers(self, extra=None):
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


def build_initials_svg_response(initials: str, *, cache_max_age: int = 300) -> HttpResponse:
    """
    Generates a crisp institutional SVG monogram avatar when a profile references a legacy
    photo path whose backing file is no longer present in storage.
    """
    clean = ''.join(ch for ch in (initials or 'U').upper() if ch.isalnum())[:2] or 'U'
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120" width="120" height="120">'
        '<rect width="120" height="120" rx="16" fill="#0f2b4c"/>'
        '<circle cx="60" cy="60" r="52" fill="#1d4e89"/>'
        f'<text x="60" y="73" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" '
        f'font-size="42" font-weight="700" fill="#ffffff">{html_escape(clean)}</text>'
        '</svg>'
    )
    resp = HttpResponse(svg, content_type='image/svg+xml')
    if cache_max_age > 0:
        resp['Cache-Control'] = f'private, max-age={cache_max_age}'
    return resp


def build_protected_file_response(
    field_file,
    *,
    default_mime: str,
    not_found_message: str,
    as_attachment: bool = False,
    filename: str | None = None,
    cache_max_age: int = 0,
    request=None,
    fallback_initials: str | None = None,
):
    """
    Stream a Django FieldFile/ImageFieldFile through FileResponse using Django's active
    Storage API in a single open() call, with ETag / If-None-Match 304 support so
    unchanged profile photos return immediately without redundant binary reads.
    """
    if not field_file or not field_file.name:
        raise Http404(not_found_message)

    etag = f'"{hashlib.md5(_normalize_storage_name(field_file.name).encode("utf-8")).hexdigest()}"'
    if request is not None and cache_max_age > 0:
        inm = request.META.get('HTTP_IF_NONE_MATCH', '').strip()
        if inm and (inm == etag or etag in [part.strip() for part in inm.split(',')]):
            resp_304 = HttpResponseNotModified()
            resp_304['ETag'] = etag
            resp_304['Cache-Control'] = f'private, max-age={cache_max_age}'
            return resp_304

    mime_type, _ = mimetypes.guess_type(field_file.name)
    try:
        file_handle = field_file.open('rb')
    except (FileNotFoundError, OSError) as exc:
        if fallback_initials:
            logger.info("Serving initials avatar fallback for missing storage file: %s", field_file.name)
            return build_initials_svg_response(fallback_initials, cache_max_age=300)
        raise Http404(not_found_message) from exc

    kwargs = {'content_type': mime_type or default_mime}
    if filename is not None:
        kwargs['as_attachment'] = as_attachment
        kwargs['filename'] = filename
    response = FileResponse(file_handle, **kwargs)
    if cache_max_age > 0:
        response['ETag'] = etag
        response['Cache-Control'] = f'private, max-age={cache_max_age}'
    return response
