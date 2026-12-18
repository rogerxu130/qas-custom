"""Private IDrive e2 storage for classroom photos and videos.

A File row keeps its original ``file_url`` for life. Once its bytes live in IDrive, the local
file stays as an empty placeholder. Media is looked up by URL and Frappe hands out any filename
that is free on disk, so the placeholder guarantees that no other photo can ever get this URL.
"""
from __future__ import annotations

import base64
import hashlib
from urllib.parse import urlparse

import frappe

from qas_custom.services.term_media_files import CHUNK

OBJECT = "Class Media Object"
# Only the two keys belong in site config. Never put them in code.
KEYS = ("class_media_access_key", "class_media_secret_key")
ENDPOINT = "https://s3.us-west-2.idrivee2.com"
REGION = "us-west-2"
BUCKET = "qas-student-artworks"


class MediaStorageError(OSError):
    """IDrive could not return trustworthy bytes. An OSError so archives report it per file."""


class MediaUnavailableError(frappe.ValidationError):
    http_status_code = 503


def object_name(file_url):
    return hashlib.sha256(str(file_url).encode()).hexdigest()[:32]


def get_object(file_url):
    """Return the tracking row for a URL, or None before migration or when untracked."""
    if not file_url or not frappe.db.table_exists(OBJECT):
        return None
    return frappe.db.get_value(OBJECT, object_name(file_url), "*", as_dict=True)


def offloaded(file_url):
    row = get_object(file_url)
    return row if row and row.status == "Offloaded" else None


def client():
    import boto3
    from botocore.config import Config

    conf = frappe.conf
    if any(not conf.get(key) for key in KEYS) or not (ENDPOINT and REGION and BUCKET):
        raise MediaStorageError("storage_not_configured")
    parsed = urlparse(ENDPOINT)
    if (parsed.scheme != "https" or not (parsed.hostname or "").endswith(".idrivee2.com") or parsed.username
            or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
        raise MediaStorageError("invalid_storage_endpoint")
    options = dict(signature_version="s3v4", connect_timeout=10, read_timeout=30, retries={"max_attempts": 2},
                   s3={"addressing_style": "path"})
    # Newer botocore adds checksum headers that S3-compatible services may reject. Content-MD5 is sent instead.
    if "request_checksum_calculation" in Config.OPTION_DEFAULTS:
        options.update(request_checksum_calculation="when_required", response_checksum_validation="when_required")
    s3 = boto3.client("s3", endpoint_url=ENDPOINT, region_name=REGION,
                      aws_access_key_id=conf.class_media_access_key, aws_secret_access_key=conf.class_media_secret_key,
                      config=Config(**options))
    return s3, BUCKET


def _call(action):
    try:
        return action()
    except MediaStorageError:
        raise
    except Exception as exc:
        # Provider messages can contain signed URLs or bucket details.
        raise MediaStorageError("storage_request_failed") from exc


def put(path, key, mime, sha256, size):
    """Upload one file. IDrive rejects bytes that do not match Content-MD5."""
    digest = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as stream:
        while data := stream.read(CHUNK):
            digest.update(data)
        stream.seek(0)
        s3, bucket = client()
        _call(lambda: s3.put_object(Bucket=bucket, Key=key, Body=stream, ContentLength=size, ContentType=mime,
                                    ContentMD5=base64.b64encode(digest.digest()).decode(), Metadata={"sha256": sha256}))
    verify(key, sha256, size)


def verify(key, sha256, size):
    s3, bucket = client()
    info = _call(lambda: s3.head_object(Bucket=bucket, Key=key))
    if int(info.get("ContentLength", -1)) != int(size) or (info.get("Metadata") or {}).get("sha256") != sha256:
        raise MediaStorageError("stored_file_mismatch")


def download(row, stream):
    """Write the stored bytes to ``stream``; raise unless they are exactly what was uploaded."""
    s3, bucket = client()
    digest, size = hashlib.sha256(), 0

    def copy():
        nonlocal size
        body = s3.get_object(Bucket=bucket, Key=row.object_key)["Body"]
        try:
            while data := body.read(CHUNK):
                digest.update(data)
                size += len(data)
                stream.write(data)
        finally:
            body.close()

    _call(copy)
    if size != int(row.size_bytes) or digest.hexdigest() != row.sha256:
        raise MediaStorageError("stored_file_mismatch")


def delete(key):
    s3, bucket = client()
    _call(lambda: s3.delete_object(Bucket=bucket, Key=key))


def read_media(file_doc):
    """Return a classroom File's bytes from wherever they live. Callers must authorize first."""
    import io

    row = offloaded(file_doc.file_url)
    if not row:
        return file_doc.get_content()
    stream = io.BytesIO()
    try:
        download(row, stream)
    except MediaStorageError as exc:
        frappe.log_error(title="Class media could not be loaded", message=f"{row.name}: {exc}")
        frappe.throw("This photo or video is temporarily unavailable. Please try again later.", MediaUnavailableError)
    return stream.getvalue()
