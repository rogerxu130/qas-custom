"""Teacher-owned uploads hand over to the existing admin Draft workflow."""
import json
import uuid
from collections import Counter

import frappe
from frappe.utils import now_datetime
from qas_custom.services import teaching_resources as resources
from qas_custom.services.teaching_resource_rules import MAX_FILES, validate_file


def manifest(files):
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        frappe.throw('Choose between 1 and 100 files.')
    result = []
    for row in files:
        if not isinstance(row, dict) or set(row) - {'filename', 'size', 'last_modified'}:
            frappe.throw('Invalid file list.')
        filename = resources.text(row.get('filename'), 200, True)
        try:
            size, _, _ = validate_file(filename, row.get('size'))
        except ValueError as exc:
            frappe.throw(str(exc))
        result.append(dict(filename=filename, size=size, last_modified=resources.text(row.get('last_modified'), 50, True)))
    if len({(r['filename'], r['size'], r['last_modified']) for r in result}) != len(result):
        frappe.throw('The same file was selected more than once.')
    return result


def owned(name, teacher, editable=False):
    doc = resources.lock_resource(name)
    if doc.uploaded_by_teacher != teacher:
        frappe.throw('This submission is unavailable.', frappe.PermissionError)
    if editable:
        resources.require_upload_resource(doc, teacher)
    return doc


def response(doc):
    # Explicit whitelist: no admin notes, assignments, storage keys or signed URLs.
    return dict(name=doc.name, title=doc.title, summary=doc.summary,
                submitted=bool(doc.submitted_at), files=json.loads(doc.submission_files))


def start(data, teacher):
    try:
        request_id = str(uuid.UUID(str(data.get('request_id'))))
    except ValueError:
        frappe.throw('Invalid submission identifier.')
    title = resources.text(data.get('title'), 200, True)
    summary = resources.text(data.get('summary'), 2000)
    files = manifest(data.get('files'))
    # Serialize retries for this teacher before looking up the unique request ID.
    frappe.db.sql('SELECT name FROM `tabTeacher` WHERE name=%s FOR UPDATE', (teacher,))
    existing = frappe.db.get_value(resources.RESOURCE, {'submission_request_id': request_id}, 'name', for_update=True)
    if existing:
        doc = owned(existing, teacher)
        if json.loads(doc.submission_files) != files:
            frappe.throw('Reselect the original files to resume this submission.')
        if not doc.submitted_at:
            resources.require_upload_resource(doc, teacher)
            doc.title, doc.summary = title, summary
            doc.save(ignore_permissions=True)
        return response(doc)
    doc = frappe.get_doc(dict(doctype=resources.RESOURCE, title=title, summary=summary,
        status='Draft', uploaded_by_teacher=teacher, submission_request_id=request_id,
        submission_files=json.dumps(files)))
    doc.insert(ignore_permissions=True)
    return response(doc)


def submit(data, teacher):
    doc = owned(data.get('resource'), teacher)
    if doc.submitted_at:
        return response(doc)
    resources.require_upload_resource(doc, teacher)
    files = frappe.db.sql("SELECT name,filename,size_bytes,last_modified,status FROM `tabTeaching Resource File` WHERE resource=%s AND status IN ('Uploading','Ready') FOR UPDATE", (doc.name,), as_dict=True)
    expected = Counter((r['filename'], r['size'], r['last_modified']) for r in json.loads(doc.submission_files))
    actual = Counter((r.filename, int(r.size_bytes), r.last_modified) for r in files)
    if not files or actual != expected or any(r.status != 'Ready' for r in files):
        frappe.throw('Finish uploading every selected file before submitting.')
    doc.submitted_at = now_datetime()
    doc.save(ignore_permissions=True)
    resources.audit(doc, 'Teacher submitted resource for school review.')
    return response(doc)


def manage(action, data=None):
    teacher = resources.teacher_name()
    data = resources.payload(data or {})
    allowed = {
        'start': {'request_id', 'title', 'summary', 'files'},
        'resume': {'resource'},
        'submit': {'resource'},
        'init_upload': {'resource', 'filename', 'size', 'last_modified', 'request_id', 'replaces'},
        'upload_state': {'file', 'part'},
        'complete_upload': {'file'},
        'cancel_upload': {'file'},
    }
    if action not in allowed or set(data) - allowed[action]:
        frappe.throw('This teacher submission action is not allowed.', frappe.PermissionError)
    if action == 'start':
        return start(data, teacher)
    if action == 'resume':
        doc = owned(data.get('resource'), teacher)
        return response(doc)
    if action == 'submit':
        return submit(data, teacher)
    if action == 'init_upload':
        doc = owned(data.get('resource'), teacher, editable=True)
        signature = (data.get('filename'), data.get('size'), str(data.get('last_modified') or ''))
        if signature not in [(r['filename'], r['size'], r['last_modified']) for r in json.loads(doc.submission_files)]:
            frappe.throw('Only files selected for this submission can be uploaded.')
        # File recovery uses a deterministic server-side ID even after a lost browser response.
        data['request_id'] = str(uuid.uuid5(uuid.UUID(doc.submission_request_id), json.dumps(signature)))
        return resources.init_upload(data, teacher=teacher)
    if action == 'upload_state':
        return resources.upload_state(data.get('file'), data.get('part'), teacher=teacher)
    if action == 'complete_upload':
        return resources.complete_upload(data.get('file'), teacher=teacher)
    return resources.cancel_upload(data.get('file'), teacher=teacher)
