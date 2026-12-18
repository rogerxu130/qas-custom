"""Move older published classroom media from Frappe to IDrive e2.

Nothing here expires or deletes media by age. Objects are removed from IDrive only after an
administrator has deleted the underlying File.

Site config ``class_media_mode``:
    off      no files are moved; media already in IDrive stays readable (default)
    copy     copy eligible files to IDrive and leave Frappe untouched
    free     also empty the Frappe copy of verified files
    restore  bring every moved file back to Frappe
"""
from __future__ import annotations

import mimetypes
import os
import shutil
import time
import uuid
from pathlib import Path

import frappe
from frappe.utils import add_days, add_to_date, cint, get_datetime, now_datetime

from qas_custom.services import class_media_storage as storage
from qas_custom.services import term_media
from qas_custom.services.term_media_files import hash_file

OBJECT = storage.OBJECT
MODES = {"off", "copy", "free", "restore"}
BUDGET_SECONDS = 2400
MAX_ATTEMPTS = 5
PAGE = 200
# An upload already in progress may still link to this file through Frappe's duplicate check.
ARM_HOURS = 1


def settings():
    mode = str(frappe.conf.get("class_media_mode") or "off").strip().lower()
    if mode not in MODES:
        mode = "off"
    terms = frappe.conf.get("class_media_terms") or []
    if isinstance(terms, str):
        terms = terms.split(",")
    days = frappe.conf.get("class_media_retain_days")
    return frappe._dict(mode=mode, terms=[str(term).strip() for term in terms if str(term).strip()],
                        retain_days=max(1, cint(days)) if days is not None else 30)


def enqueue_run():
    if not frappe.db.table_exists(OBJECT):
        return
    if settings().mode == "off" and not frappe.db.exists(OBJECT, {"status": "Deleting"}):
        return
    frappe.enqueue("qas_custom.services.class_media_offload.run", queue="long", timeout=BUDGET_SECONDS + 900,
                   job_id="class_media_offload", deduplicate=True)


def run(budget=BUDGET_SECONDS):
    options = settings()
    deadline = time.monotonic() + budget
    try:
        storage.client()
    except storage.MediaStorageError as exc:
        frappe.log_error(title="Class media storage is not ready", message=str(exc))
        return {}
    result = {"deleted": _each(_rows({"status": "Deleting"}), _delete_one, deadline)}
    if options.mode == "restore":
        result["restored"] = _each(_rows({"status": "Offloaded"}), _restore_one, deadline)
    elif options.mode in {"copy", "free"}:
        # Release first: it frees space and works only on files copied by an earlier run.
        if options.mode == "free":
            result["cleared"] = _each(_rows({"status": "Offloaded", "local_cleared": 0}), _clear_one, deadline)
            result["released"] = _each(_rows(_in_scope({"status": "Copied"}, options)), _release_one, deadline)
        retry = _in_scope({"status": ["in", ["Copying", "Failed"]], "attempts": ["<", MAX_ATTEMPTS]}, options)
        result["copied"] = _each(_rows(retry), _retry_one, deadline)
        result["copied"] += _each(_candidates(options), _copy_new, deadline)
    return result


def _in_scope(filters, options):
    return {**filters, "term": ["in", options.terms]} if options.terms else filters


def _rows(filters):
    # Snapshot names: processing changes the very status being filtered on.
    return frappe.get_all(OBJECT, filters=filters, pluck="name", order_by="creation asc", limit_page_length=0)


def _each(items, action, deadline):
    done = 0
    for item in items:
        if time.monotonic() >= deadline:
            break
        try:
            done += bool(action(item))
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            frappe.log_error(title="Class media file could not be processed")
            frappe.db.commit()
    return done


def _candidates(options):
    """Yield published, untracked private media older than the retention period, oldest first."""
    sources = (
        ("photo", "`tabSession Photo Post`", "JOIN `tabSession Photo Item` i ON i.parent = p.name AND i.parenttype = 'Session Photo Post' AND i.parentfield = 'photos'", "i.name", "i.idx", "i.image"),
        ("video", "`tabSession Video Post`", "", "p.name", "0", "p.video"),
    )
    values = {"cutoff": add_days(now_datetime(), -options.retain_days), "terms": tuple(options.terms), "page": PAGE}
    for kind, table, join, row, idx, url in sources:
        after = ("1900-01-01", "", "")
        while True:
            rows = frappe.db.sql(f"""
                SELECT %(kind)s AS kind, p.name AS post, {row} AS `row`, {idx} AS idx, {url} AS url, w.term,
                    p.creation AS post_creation
                FROM {table} p {join}
                JOIN `tabCourse Sessions` s ON s.name = p.course_session
                JOIN `tabWeekly Timeslot` w ON w.name = s.weekly_timeslot
                WHERE p.status = 'Published' AND w.term IS NOT NULL AND COALESCE(p.posted_at, p.creation) <= %(cutoff)s
                    AND {url} LIKE '/private/files/%%' {"AND w.term IN %(terms)s" if options.terms else ""}
                    AND (p.creation, p.name, {row}) > (%(c)s, %(n)s, %(i)s)
                ORDER BY p.creation, p.name, {row} LIMIT %(page)s
            """, {**values, "kind": kind, "c": after[0], "n": after[1], "i": after[2]}, as_dict=True)
            if not rows:
                break
            after = (rows[-1].post_creation, rows[-1].post, rows[-1].row)
            names = {storage.object_name(item.url): item for item in rows}
            known = set(frappe.get_all(OBJECT, filters={"name": ["in", list(names)]}, pluck="name", limit_page_length=0))
            yield from (item for name, item in names.items() if name not in known)


def _busy(term):
    active = ["in", ["Queued", "Running"]]
    return bool(frappe.db.exists(term_media.ARCHIVE, {"term": term, "status": active})
                or frappe.db.exists(term_media.ARCHIVE, {"term": term, "cleanup_status": active}))


def _source_row(item):
    """Describe a file in the shape term_media uses for its own safety checks."""
    file = frappe.db.get_value("File", {"file_url": item.url, "attached_to_doctype": term_media.MEDIA[item.kind],
                                        "attached_to_name": item.post}, ["name", "file_name", "content_hash"], as_dict=True)
    if not file:
        return None
    return dict(kind=item.kind, post=item.post, row=item.row, idx=cint(item.idx), url=item.url, file_id=file.name,
                content_hash=file.content_hash, filename=file.file_name)


def _tracked_source(doc):
    """Find the post row again; it must still link to the tracked URL."""
    if doc.kind == "photo":
        filters = {"parent": doc.post, "parenttype": "Session Photo Post", "parentfield": "photos", "image": doc.file_url}
        item = frappe.db.get_value("Session Photo Item", filters, ["name", "idx"], as_dict=True)
    else:
        item = frappe.db.get_value("Session Video Post", {"name": doc.post, "video": doc.file_url}, ["name"], as_dict=True)
    if not item:
        return None
    return _source_row(frappe._dict(kind=doc.kind, post=doc.post, url=doc.file_url, row=item.name, idx=item.get("idx")))


def _path(file_id):
    return term_media._local_path(frappe.get_doc("File", file_id))


def _copy_new(item):
    if _busy(item.term):
        return False
    source = _source_row(item)
    doc = frappe.get_doc(dict(
        doctype=OBJECT, file_url=item.url, kind=item.kind, post=item.post, term=item.term, status="Copying",
        file_id=source["file_id"] if source else "", object_key=f"classroom/{uuid.uuid4().hex}", attempts=0))
    # Record ownership before contacting storage, so an interrupted upload is never orphaned.
    doc.insert(ignore_permissions=True, set_name=storage.object_name(item.url))
    frappe.db.commit()
    return _copy(doc, source)


def _retry_one(name):
    doc = _locked(name, {"Copying", "Failed"})
    return bool(doc) and not _busy(doc.term) and _copy(doc, _tracked_source(doc))


def _locked(name, statuses):
    term_media._lock(OBJECT, name)
    doc = frappe.get_doc(OBJECT, name)
    return doc if doc.status in statuses else None


def _set(doc, **values):
    frappe.db.set_value(OBJECT, doc.name, values)
    return True


def _skip(doc, reason):
    _disarm(doc)
    _set(doc, status="Skipped", armed_at=None, error=reason)
    return False


def _disarm(doc):
    """Give Frappe back ownership of a file that stays local, so deleting it frees its space."""
    if doc.armed_at and frappe.db.exists("File", doc.file_id):
        _restore_hash(doc.file_id)


def _restore_hash(file_id):
    from frappe.core.doctype.file.utils import get_content_hash

    path = _path(file_id)
    if path.exists():
        frappe.db.set_value("File", file_id, "content_hash", get_content_hash(path.read_bytes()), update_modified=False)


def _copy(doc, source):
    if not source:
        return _skip(doc, "file_attachment_changed")
    if term_media._shared(source, term_media._reference_fields()):
        return _skip(doc, "shared_file")
    try:
        path = _path(source["file_id"])
        sha256, size = hash_file(path)
        if not size:
            return _skip(doc, "empty_file")
        mime = mimetypes.guess_type(source["filename"] or doc.file_url)[0] or "application/octet-stream"
        storage.put(path, doc.object_key, mime, sha256, size)
    except (OSError, ValueError) as exc:
        error = str(exc) if isinstance(exc, (ValueError, storage.MediaStorageError)) else "file_unavailable"
        _set(doc, status="Failed", attempts=cint(doc.attempts) + 1, error=error[:140])
        return False
    return _set(doc, status="Copied", file_id=source["file_id"], mime=mime, size_bytes=size, sha256=sha256,
                copied_at=now_datetime(), armed_at=None, error="")


def _release_one(name):
    """First pass stops Frappe reusing the file for identical uploads; a later pass empties it."""
    term = frappe.db.get_value(OBJECT, name, "term")
    # Same lock order as archive and cleanup jobs: Term first.
    term_media._term(term, lock=True)
    if _busy(term):
        return False
    doc = _locked(name, {"Copied"})
    if not doc:
        return False
    source = _tracked_source(doc)
    if not source or source["file_id"] != doc.file_id:
        return _skip(doc, "file_attachment_changed")
    if not doc.armed_at:
        frappe.db.set_value("File", doc.file_id, "content_hash", None, update_modified=False)
        _set(doc, armed_at=now_datetime())
        return False
    if get_datetime(doc.armed_at) > add_to_date(now_datetime(), hours=-ARM_HOURS):
        return False
    term_media._lock("File", doc.file_id)
    if term_media._shared(source, term_media._reference_fields()):
        return _skip(doc, "shared_file")
    if hash_file(_path(doc.file_id)) != (doc.sha256, cint(doc.size_bytes)):
        return _skip(doc, "file_changed")
    try:
        storage.verify(doc.object_key, doc.sha256, doc.size_bytes)
    except storage.MediaStorageError as exc:
        # Keep the Frappe copy and upload it again on the next run.
        _disarm(doc)
        _set(doc, status="Failed", attempts=0, armed_at=None, error=str(exc)[:140])
        return False
    _set(doc, status="Offloaded", offloaded_at=now_datetime(), local_cleared=0, error="")
    # Readers must switch to IDrive before the local bytes disappear.
    frappe.db.commit()
    return _clear_one(name)


def _clear_one(name):
    doc = _locked(name, {"Offloaded"})
    if not doc or doc.local_cleared:
        return False
    path = _path(doc.file_id)
    twin = _unreferenced_twin(doc, path)
    if twin:
        twin.unlink()
    # Emptied last: the twin is identified from these bytes, so an interrupted run can repeat both steps.
    _empty(path)
    return _set(doc, local_cleared=1)


def _unreferenced_twin(doc, path):
    """Find the extra copy Frappe's save_file leaves behind.

    It writes ``name.jpg``, then inserting the File writes ``name<last 6 of content hash>.jpg`` and
    links only that one. Return the first copy only if it is identical and nothing refers to it.
    """
    from frappe.core.doctype.file.utils import get_content_hash

    if not path.exists() or path.stat().st_size != cint(doc.size_bytes):
        return None
    suffix = get_content_hash(path.read_bytes())[-6:]
    if not path.stem.endswith(suffix) or path.stem == suffix:
        return None
    twin = path.with_name(path.stem[:-6] + path.suffix)
    if twin.is_symlink() or not twin.is_file() or hash_file(twin) != (doc.sha256, cint(doc.size_bytes)):
        return None
    reference = dict(url=f"/private/files/{twin.name}", file_id="", content_hash=None, kind=doc.kind, row="", post=doc.post)
    return None if term_media._shared(reference, term_media._reference_fields()) else twin


def _empty(path):
    if path.exists():
        os.truncate(path, 0)


def _restore_one(name):
    doc = _locked(name, {"Offloaded"})
    if not doc:
        return False
    path = _path(doc.file_id)
    if shutil.disk_usage(path.parent).free < cint(doc.size_bytes) + 512 * 1024 * 1024:
        raise OSError("insufficient_storage")
    temporary = path.with_name(f".{doc.name}.restore")
    try:
        with open(temporary, "wb") as stream:
            storage.download(doc, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    _restore_hash(doc.file_id)
    return _set(doc, status="Copied", armed_at=None, offloaded_at=None, local_cleared=0)


def on_file_trash(doc, method=None):
    """An administrator deleted the File: remove its IDrive object once that deletion commits."""
    row = storage.get_object(doc.file_url)
    if not row or row.status == "Deleting":
        return
    if frappe.db.exists("File", {"file_url": doc.file_url, "name": ["!=", doc.name]}):
        return
    frappe.db.set_value(OBJECT, row.name, "status", "Deleting")


def _delete_one(name):
    doc = _locked(name, {"Deleting"})
    if not doc:
        return False
    storage.delete(doc.object_key)
    # The filename may already belong to a newer upload, whose bytes must not be touched.
    if not frappe.db.exists("File", {"file_url": doc.file_url}):
        _empty(Path(frappe.get_site_path("private", "files", os.path.basename(doc.file_url))))
    frappe.delete_doc(OBJECT, name, ignore_permissions=True, force=True)
    return True
