"""File storage for comment attachments (screenshots, PDFs, client emails).

Local disk by default (instance/uploads). In production on Cloud Run the disk is wiped on every
deploy, so set UPLOAD_BUCKET to a Google Cloud Storage bucket name and files go there instead.
"""
from __future__ import annotations

import mimetypes
import os
import secrets

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "heic", "pdf", "eml", "msg", "txt"}
MAX_FILE_BYTES = 10 * 1024 * 1024
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}


class UploadError(Exception):
    pass


def extension(filename: str) -> str:
    return filename.rsplit(".", 1)[-1].lower() if "." in filename else ""


def _bucket():
    name = os.environ.get("UPLOAD_BUCKET")
    if not name:
        return None
    from google.cloud import storage  # imported only when a bucket is configured

    return storage.Client().bucket(name)


def save(file_storage, upload_dir: str, allow_svg: bool = False) -> tuple[str, int, str]:
    """Validate and store an uploaded file. Returns (stored_name, size, content_type)."""
    original = file_storage.filename or "file"
    ext = extension(original)
    if ext not in ALLOWED_EXTENSIONS and not (allow_svg and ext == "svg"):
        raise UploadError(f"“{original}” can't be uploaded – allowed: images, PDF and email files.")
    data = file_storage.read()
    if not data:
        raise UploadError(f"“{original}” is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise UploadError(f"“{original}” is larger than 10 MB.")
    content_type = mimetypes.guess_type(original)[0] or "application/octet-stream"
    stored = f"{secrets.token_hex(16)}.{ext}"
    bucket = _bucket()
    if bucket is not None:
        bucket.blob(stored).upload_from_string(data, content_type=content_type)
    else:
        os.makedirs(upload_dir, exist_ok=True)
        with open(os.path.join(upload_dir, stored), "wb") as fh:
            fh.write(data)
    return stored, len(data), content_type


def load(stored_name: str, upload_dir: str) -> bytes | None:
    bucket = _bucket()
    if bucket is not None:
        blob = bucket.blob(stored_name)
        return blob.download_as_bytes() if blob.exists() else None
    path = os.path.join(upload_dir, os.path.basename(stored_name))
    if not os.path.exists(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()
