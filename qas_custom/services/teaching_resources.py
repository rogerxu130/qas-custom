"""Teaching resource catalog, transactional grants and resumable direct uploads."""
import json
import uuid
from datetime import date, datetime

import frappe
from frappe.utils import cint, get_datetime, now_datetime, add_days

from qas_custom.services import teaching_resource_storage as storage
from qas_custom.services.teaching_resource_rules import MAX_FILES, PART_SIZE, ZONE, link_lifetime, part_count, validate_file, validate_parts, normalize_tag, is_metadata_file

RESOURCE = 'Teaching Resource'
FILE = 'Teaching Resource File'
ASSIGN = 'Teaching Resource Assignment'
GRANT = 'Teaching Resource Teacher Grant'
TAG = 'Teaching Resource Tag'
TAG_LINK = 'Teaching Resource Tag Link'


def enabled():
    return bool(cint(frappe.conf.get('teaching_resources_enabled')))


def require_user(admin=False, allow_support=False):
    if not enabled():
        frappe.throw('Teaching resources are not enabled on this site.')
    request = frappe.request
    token = (request.headers.get('X-QAS-Support-View-Token') or getattr(frappe, 'form_dict', {}).get('support_token')) if request else None
    if token:
        if admin or not allow_support:
            frappe.throw('This is a read-only support view. Changes are not allowed.', frappe.PermissionError)
        from qas_custom.services.support_view import resolve_support_view_token
        return resolve_support_view_token(target_type='Teacher', token=token, require_token=True)
    user = frappe.session.user
    if user == 'Guest' or not frappe.db.get_value('User', user, 'enabled'):
        frappe.throw('An active login is required.', frappe.PermissionError)
    if admin and not set(frappe.get_roles(user)).intersection({'School Admin', 'System Manager'}):
        frappe.throw('School Admin access is required.', frappe.PermissionError)


def teacher_name(allow_support=False):
    from qas_custom.services.teacher_portal import _require_teacher
    context = require_user(allow_support=allow_support)
    teacher = context['target'] if context else _require_teacher().name
    if frappe.db.get_value('Teacher', teacher, 'status') != 'Active':
        frappe.throw('An active teacher record is required.', frappe.PermissionError)
    return teacher


def payload(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            frappe.throw('Invalid request data.')
    if not isinstance(value, dict):
        frappe.throw('Request data must be an object.')
    return value


def text(value, maximum, required=False):
    value = str(value or '').strip()
    if (required and not value) or len(value) > maximum:
        frappe.throw(f'Enter text between {1 if required else 0} and {maximum} characters.')
    return value


def lock_resource(name, modified=None):
    rows = frappe.db.sql('SELECT name FROM `tabTeaching Resource` WHERE name=%s FOR UPDATE', (name,))
    if not rows:
        frappe.throw('Teaching resource not found.', frappe.DoesNotExistError)
    doc = frappe.get_doc(RESOURCE, name, for_update=True)
    if modified is not None and str(doc.modified) != str(modified):
        frappe.throw('This resource changed. Reload before editing.', frappe.TimestampMismatchError)
    return doc


def require_editable(doc):
    if doc.status in ('Deleting', 'Deleted'):
        frappe.throw('Deletion is in progress. Retry deletion before making other changes.')


def audit(doc, message):
    doc.add_comment('Info', message)


def scope_sql(teacher, params):
    params.update(teacher=teacher, today=datetime.now(ZONE).date())
    return '''a.term IN (SELECT name FROM `tabTerm` WHERE status='Active' AND end_date >= %(today)s)
    AND EXISTS (SELECT 1 FROM `tabCampus` c WHERE c.name=a.campus AND c.status='Active')
    AND EXISTS (SELECT 1 FROM `tabCourse` c WHERE c.name=a.course AND c.status='Active')
    AND EXISTS (SELECT 1 FROM `tabWeekly Timeslot` w WHERE w.term=a.term AND w.campus=a.campus AND w.course=a.course
      AND (w.teacher=%(teacher)s OR EXISTS (SELECT 1 FROM `tabCourse Sessions` cs WHERE cs.weekly_timeslot=w.name AND cs.teacher_override=%(teacher)s AND cs.status <> 'Cancelled')))'''


def resource_access_sql(teacher, params):
    scope = scope_sql(teacher, params)
    return f'''r.status='Published' AND (
      EXISTS (SELECT 1 FROM `tabTeaching Resource Teacher Grant` g WHERE g.resource=r.name AND g.teacher=%(teacher)s)
      OR EXISTS (SELECT 1 FROM `tabTeaching Resource Assignment` a WHERE a.resource=r.name AND {scope}))'''


def teacher_assignments(resources, teacher):
    if not resources:
        return []
    params = {f'resource{i}': name for i, name in enumerate(resources)}
    placeholders = ','.join(f'%(resource{i})s' for i in range(len(resources)))
    scope = scope_sql(teacher, params)
    return frappe.db.sql(f'''SELECT a.resource,a.name,a.term,a.campus,a.course,a.note,t.end_date,
        COALESCE(NULLIF(t.term_name,''),a.term) AS term_label,
        COALESCE(NULLIF(c.campus_name,''),a.campus) AS campus_label,
        COALESCE(NULLIF(k.course_name,''),a.course) AS course_label
        FROM `tabTeaching Resource Assignment` a JOIN `tabTerm` t ON t.name=a.term
        JOIN `tabCampus` c ON c.name=a.campus JOIN `tabCourse` k ON k.name=a.course
        WHERE a.resource IN ({placeholders}) AND {scope} ORDER BY a.term,a.campus,a.course''', params, as_dict=True)


def teacher_access(name, teacher):
    if frappe.db.get_value(RESOURCE, name, 'status') != 'Published':
        frappe.throw('This resource is unavailable.', frappe.PermissionError)
    direct = bool(frappe.db.exists(GRANT, {'resource': name, 'teacher': teacher}))
    assignments = teacher_assignments([name], teacher)
    lifetime = link_lifetime([r.end_date for r in assignments], direct=direct)
    if not lifetime:
        frappe.throw('You no longer have access to this resource.', frappe.PermissionError)
    return assignments, lifetime


def catalog(filters=None, offset=0, admin=False):
    require_user(admin, allow_support=not admin)
    filters = payload(filters or {})
    if admin and cint(filters.get('review_queue')):
        filters = {key: value for key, value in filters.items() if key not in ('assignment_status', 'assignment_term', 'term', 'campus', 'course')}
        filters['status'] = 'Draft'
    params = {'offset': max(0, cint(offset))}
    conditions = ["r.status <> 'Deleted'"]
    if not admin:
        teacher = teacher_name(allow_support=True)
        conditions.append(resource_access_sql(teacher, params))
    elif filters.get('status'):
        conditions.append('r.status=%(status)s')
        params['status'] = filters['status']
    if admin:
        conditions.append("(COALESCE(r.uploaded_by_teacher,'')='' OR r.submitted_at IS NOT NULL)")
        if cint(filters.get('review_queue')):
            conditions.append("COALESCE(r.uploaded_by_teacher,'')<>''")
        if filters.get('uploaded_by_teacher'):
            conditions.append('r.uploaded_by_teacher=%(uploaded_by_teacher)s')
            params['uploaded_by_teacher'] = text(filters['uploaded_by_teacher'], 140, True)
    order_by = 'r.modified DESC,r.name'
    query = text(filters.get('query'), 200)
    if query:
        matches = ['r.title LIKE %(query)s', 'r.summary LIKE %(query)s']
        if admin:
            matches = ['r.admin_note LIKE %(query)s',
                'EXISTS (SELECT 1 FROM `tabTeaching Resource Tag Link` sl JOIN `tabTeaching Resource Tag` st ON st.name=sl.tag WHERE sl.resource=r.name AND st.tag LIKE %(query)s)',
                *matches]
            order_by = 'CASE ' + ' '.join(f'WHEN {match} THEN {rank}' for rank, match in enumerate(matches)) + ' ELSE 4 END,' + order_by
        conditions.append('(' + ' OR '.join(matches) + ')')
        params['query'] = '%' + query + '%'
    if admin and filters.get('tag'):
        conditions.append('EXISTS (SELECT 1 FROM `tabTeaching Resource Tag Link` l JOIN `tabTeaching Resource Tag` t ON t.name=l.tag WHERE l.resource=r.name AND t.tag=%(tag)s)')
        params['tag'] = text(filters['tag'], 100).casefold()
    selected = []
    for key in ('term', 'campus', 'course'):
        if admin and filters.get('assignment_term') and key == 'term':
            continue
        if filters.get(key):
            selected.append(f'a.{key}=%({key})s')
            params[key] = filters[key]
    if admin and filters.get('assignment_term'):
        params['assignment_term'] = filters['assignment_term']
        if selected:
            selected.append('a.term=%(assignment_term)s')
        if filters.get('assignment_status') in ('assigned', 'unassigned'):
            negation = 'NOT ' if filters['assignment_status'] == 'unassigned' else ''
            conditions.append(negation + 'EXISTS (SELECT 1 FROM `tabTeaching Resource Assignment` a WHERE a.resource=r.name AND a.term=%(assignment_term)s)')
    if selected:
        scope = '' if admin else ' AND ' + scope_sql(teacher, params)
        conditions.append('EXISTS (SELECT 1 FROM `tabTeaching Resource Assignment` a WHERE a.resource=r.name AND ' + ' AND '.join(selected) + scope + ')')
    fields = 'r.name,r.title,r.summary,r.status,r.modified' + (',r.admin_note,r.uploaded_by_teacher,r.submitted_at' if admin else '')
    rows = frappe.db.sql('SELECT ' + fields + ' FROM `tabTeaching Resource` r WHERE ' + ' AND '.join(conditions) + ' ORDER BY ' + order_by + ' LIMIT 31 OFFSET %(offset)s', params, as_dict=True)
    items = rows[:30]
    if admin:
        add_admin_tags(items)
    if admin and filters.get('assignment_term'):
        add_assignment_summaries(items, filters['assignment_term'])
    if not admin:
        by_resource = {row.name: [] for row in items}
        for assignment in teacher_assignments(list(by_resource), teacher):
            by_resource[assignment.resource].append(assignment)
        for row in items:
            row['assignments'] = by_resource[row.name]
    return {'items': items, 'has_more': len(rows) > 30}


def admin_tags():
    require_user(True)
    return frappe.db.sql("""SELECT t.tag, COUNT(DISTINCT r.name) AS resource_count
        FROM `tabTeaching Resource Tag` t
        LEFT JOIN `tabTeaching Resource Tag Link` l ON l.tag=t.name
        LEFT JOIN `tabTeaching Resource` r ON r.name=l.resource AND r.status <> 'Deleted'
        GROUP BY t.name, t.tag ORDER BY t.tag""", as_dict=True)


def add_admin_tags(items):
    if not items:
        return
    by_resource = {row.name: [] for row in items}
    params = {f'resource{i}': name for i, name in enumerate(by_resource)}
    placeholders = ','.join(f'%(resource{i})s' for i in range(len(by_resource)))
    tags = frappe.db.sql(f'''SELECT l.resource,t.tag FROM `tabTeaching Resource Tag Link` l
        JOIN `tabTeaching Resource Tag` t ON t.name=l.tag
        WHERE l.resource IN ({placeholders}) ORDER BY t.tag''', params, as_dict=True)
    for tag in tags:
        by_resource[tag.resource].append(tag.tag)
    for row in items:
        row['tags'] = by_resource[row.name]


def add_assignment_summaries(items, term):
    # One query for the page, including unassigned resources in the catalog.
    by_resource = {row.name: [] for row in items}
    if not by_resource:
        return
    assignments = frappe.get_all(ASSIGN, filters={'resource': ['in', list(by_resource)]},
        fields=['resource', 'term', 'campus', 'course'], order_by='term desc,campus asc,course asc', limit_page_length=0)
    for assignment in assignments:
        by_resource[assignment.resource].append(assignment)
    for row in items:
        assigned = by_resource[row.name]
        row['term_assignment_count'] = sum(a.term == term for a in assigned)
        row['other_term_assignments'] = [a for a in assigned if a.term != term]


def require_assignment_term(term):
    if not isinstance(term, str) or not term:
        frappe.throw('Select a term before saving assignments. / 请先选择分配学期。')
    rows = frappe.db.sql('SELECT status,end_date FROM `tabTerm` WHERE name=%s FOR UPDATE', (term,), as_dict=True)
    if not rows:
        frappe.throw('Select a valid term. / 请选择有效学期。')
    row = rows[0]
    try:
        expired = date.fromisoformat(str(row.end_date)) < datetime.now(ZONE).date()
    except (ValueError, TypeError):
        frappe.throw('Fix the term end date before assigning resources. / 请先修复学期结束日期。')
    if row.status not in ('Active', 'Upcoming') or expired:
        frappe.throw('Past term assignments are read-only. / 已结束学期的分配记录仅供查看。')


def detail(name, admin=False):
    require_user(admin, allow_support=not admin)
    allowed, _ = ([], 0) if admin else teacher_access(name, teacher_name(allow_support=True))
    doc = frappe.get_doc(RESOURCE, name)
    result = {key: doc.get(key) for key in ('name', 'title', 'summary', 'status', 'modified')}
    file_filters = {'resource': name, 'status': ['in', ['Uploading', 'Ready']] if admin else 'Ready'}
    if not admin:
        file_filters['is_visible'] = 1
    preview_fields = ['preview_status', 'preview_error', 'preview_size_bytes'] if admin else []
    result['files'] = frappe.get_all(FILE, filters=file_filters, fields=['name', 'filename', 'label', 'kind', 'size_bytes', 'status', 'sort_order', 'last_modified', 'replaces', 'is_visible'] + preview_fields, order_by='sort_order asc,creation asc', limit_page_length=0)
    result['assignments'] = frappe.get_all(ASSIGN, filters={'resource': name}, fields=['name', 'term', 'campus', 'course', 'note'], limit_page_length=0) if admin else allowed
    # Older teacher pages expect this key; never send their internal tag values.
    result['tags'] = []
    if admin:
        result['admin_note'] = doc.get('admin_note') or ''
        imported = import_data(doc)
        result['import_source'] = ({**imported['course'], 'complete': imported.get('complete', False)} if imported else None)
        result['tags'] = [r.tag for r in frappe.db.sql('SELECT t.tag FROM `tabTeaching Resource Tag Link` l JOIN `tabTeaching Resource Tag` t ON t.name=l.tag WHERE l.resource=%s ORDER BY t.tag', (name,), as_dict=True)]
        result.update({key: doc.get(key) for key in ('uploaded_by_teacher', 'submitted_at')})
        result['teachers'] = frappe.get_all(GRANT, filters={'resource': name}, pluck='teacher', limit_page_length=0)
    return result


def save(data):
    require_user(True)
    data = payload(data)
    if data.get('name'):
        if not data.get('modified'):
            frappe.throw('Reload this resource before saving.')
        doc = lock_resource(data['name'], data['modified'])
        require_editable(doc)
    else:
        doc = frappe.new_doc(RESOURCE)
        doc.status = 'Draft'
    doc.title = text(data.get('title'), 200, True)
    doc.summary = text(data.get('summary'), 2000)
    if 'admin_note' in data:
        doc.admin_note = text(data['admin_note'], 2000)
    assignments = data.get('assignments', [])
    teachers = data.get('teachers', [])
    tags = data.get('tags', [])
    if not all(isinstance(v, list) for v in (assignments, teachers, tags)) or max(len(assignments), len(teachers), len(tags)) > 100:
        frappe.throw('Use lists with at most 100 assignments, teachers or tags.')
    assignment_term = data.get('assignment_term')
    # Older clients must never replace all historical assignments.
    if 'assignments' in data and (assignment_term or assignments or data.get('name')):
        require_assignment_term(assignment_term)
    unique = set()
    for row in assignments:
        if not isinstance(row, dict):
            frappe.throw('Invalid assignment data.')
        if row.get('term') != assignment_term:
            frappe.throw('Assignments must belong to the selected term. / 只能保存所选学期的分配。')
        for key, doctype in (('term', 'Term'), ('campus', 'Campus'), ('course', 'Course')):
            if not frappe.db.exists(doctype, row.get(key)):
                frappe.throw(f'Select a valid {key}.')
        combination = tuple(row[k] for k in ('term', 'campus', 'course'))
        if combination in unique:
            frappe.throw('Each term, campus and course combination can be assigned once.')
        unique.add(combination)
        row['note'] = text(row.get('note'), 2000)
    for teacher in teachers:
        if not isinstance(teacher, str) or not frappe.db.exists('Teacher', {'name': teacher, 'status': 'Active'}):
            frappe.throw('Only Active teachers can receive direct access. Refresh and select an active teacher.')
    if any(not isinstance(tag, str) for tag in tags):
        frappe.throw('Tags must be text.')
    try:
        clean_tags = sorted({normalize_tag(t) for t in tags})
    except ValueError as exc:
        frappe.throw(str(exc))
    doc.save(ignore_permissions=True)
    if 'assignments' in data and assignment_term:
        for child in frappe.get_all(ASSIGN, filters={'resource': doc.name, 'term': assignment_term}, pluck='name', limit_page_length=0):
            frappe.delete_doc(ASSIGN, child, ignore_permissions=True)
    for doctype in (GRANT, TAG_LINK):
        for child in frappe.get_all(doctype, filters={'resource': doc.name}, pluck='name', limit_page_length=0):
            frappe.delete_doc(doctype, child, ignore_permissions=True)
    for row in assignments:
        frappe.get_doc(dict(doctype=ASSIGN, resource=doc.name, **{k: row[k] for k in ('term', 'campus', 'course', 'note')})).insert(ignore_permissions=True)
    for teacher in set(teachers):
        frappe.get_doc(dict(doctype=GRANT, resource=doc.name, teacher=teacher)).insert(ignore_permissions=True)
    for tag in clean_tags:
        tag_id = frappe.db.get_value(TAG, {'tag': tag}, 'name')
        if not tag_id:
            tag_id = frappe.get_doc(dict(doctype=TAG, tag=tag)).insert(ignore_permissions=True).name
        frappe.get_doc(dict(doctype=TAG_LINK, resource=doc.name, tag=tag_id)).insert(ignore_permissions=True)
    audit(doc, f'Resource details and teacher grants saved; assignment term: {assignment_term or "unchanged"}.')
    if 'files' in data:
        return edit_files({'resource': doc.name, 'modified': str(doc.modified), 'files': data['files']})
    return detail(doc.name, True)


def lifecycle(action, name, modified, confirmation=''):
    require_user(True)
    if not modified:
        frappe.throw('Reload this resource before changing its status.')
    doc = lock_resource(name, modified)
    if action in ('delete', 'delete_draft'):
        if action == 'delete_draft':
            if doc.status != 'Draft' or confirmation != doc.title:
                frappe.throw('Only selected drafts can be deleted. / 只能删除所选草稿。')
        elif doc.status not in ('Archived', 'Deleting') or confirmation != doc.title:
            frappe.throw('Archive first, then type the resource title to permanently delete its files.')
        doc.status = 'Deleting'
        doc.save(ignore_permissions=True)
        audit(doc, 'Permanent deletion requested.')
        frappe.db.commit()
        cleanup_resource(name)
        return {'deleted': frappe.db.get_value(RESOURCE, name, 'status') == 'Deleted'}
    require_editable(doc)
    if action == 'publish':
        imported = import_data(doc)
        if imported and not imported.get('complete'):
            frappe.throw('Finish every XML attachment before publishing. / 请先完成 XML 中全部附件的上传。')
        if getattr(doc, 'uploaded_by_teacher', None) and not getattr(doc, 'submitted_at', None):
            frappe.throw('This teacher has not finished submitting the resource.')
        if not frappe.db.exists(FILE, {'resource': name, 'status': 'Ready'}) or frappe.db.exists(FILE, {'resource': name, 'status': 'Uploading'}):
            frappe.throw('Finish or cancel uploads, and keep at least one ready file before publishing.')
        doc.status = 'Published'
        frappe.db.sql("UPDATE `tabTeaching Resource File` SET is_visible=1 WHERE resource=%s AND status='Ready'", (name,))
    elif action == 'archive':
        doc.status = 'Archived'
    elif action == 'restore' and doc.status == 'Archived':
        doc.status = 'Draft'
    else:
        frappe.throw('Invalid resource action.')
    doc.save(ignore_permissions=True)
    audit(doc, f'Resource {action}.')
    return detail(name, True)


def options():
    require_user(True)
    result = {}
    for key, doctype, label in (('terms', 'Term', 'term_name'), ('campuses', 'Campus', 'campus_name'), ('courses', 'Course', 'course_name'), ('teachers', 'Teacher', 'teacher_name')):
        meta = frappe.get_meta(doctype)
        label = label if meta.has_field(label) else 'name'
        fields = list(dict.fromkeys(['name', label] + (['status'] if meta.has_field('status') else [])))
        if key == 'terms':
            fields += ['start_date', 'end_date']
        option_filters = {}
        if doctype == 'Teacher':
            option_filters['status'] = 'Active'
        elif doctype == 'Course':
            option_filters['is_makeup_course'] = 0
        result[key] = frappe.get_all(doctype, filters=option_filters, fields=fields, limit_page_length=0)
    result['draft_deletion_version'] = 1
    result['xml_import_version'] = 1
    result['ppt_previews_version'] = 1
    result['assignment_terms_version'] = 1
    result['today'] = datetime.now(ZONE).date().isoformat()
    result['tags'] = frappe.get_all(TAG, pluck='tag', order_by='tag', limit_page_length=0)
    return result


def require_upload_resource(doc, teacher=None):
    require_editable(doc)
    if teacher and (doc.uploaded_by_teacher != teacher or doc.status != 'Draft' or doc.submitted_at):
        frappe.throw('This submission cannot be changed.', frappe.PermissionError)


def require_uploader(teacher=None):
    if teacher is None:
        require_user(True)
    elif teacher_name() != teacher:
        frappe.throw('This submission is unavailable.', frappe.PermissionError)


def upload_result(doc, teacher=None):
    if teacher:
        return {'name': doc.name, 'status': doc.status}
    return detail(doc.name, True)


def file_lock(name, teacher=None):
    resource = frappe.db.get_value(FILE, name, 'resource')
    if not resource:
        frappe.throw('File not found.')
    doc = lock_resource(resource)
    require_upload_resource(doc, teacher)
    frappe.db.sql('SELECT name FROM `tabTeaching Resource File` WHERE name=%s FOR UPDATE', (name,))
    return doc, frappe.get_doc(FILE, name, for_update=True)


def init_upload(data, teacher=None):
    require_uploader(teacher)
    data = payload(data)
    doc = lock_resource(data.get('resource'))
    require_upload_resource(doc, teacher)
    try:
        size, kind, mime = validate_file(data.get('filename'), data.get('size'))
        uuid.UUID(str(data.get('request_id')))
    except ValueError as exc:
        frappe.throw(str(exc))
    if teacher and data.get('replaces'):
        frappe.throw('Teachers cannot replace resource files.', frappe.PermissionError)
    existing = frappe.db.get_value(FILE, {'request_id': data['request_id']}, 'name', for_update=True)
    if existing:
        file = frappe.get_doc(FILE, existing)
        if file.resource != doc.name or file.filename != data['filename'] or int(file.size_bytes) != size:
            frappe.throw('This upload identifier belongs to a different file.')
        if file.status in ('Cancelled', 'Retired', 'Deleting'):
            frappe.throw('Start a new upload for this file.')
        return {'file': file.name, 'status': file.status, 'part_size': PART_SIZE}
    replaces = data.get('replaces')
    if replaces and not frappe.db.exists(FILE, {'name': replaces, 'resource': doc.name, 'status': 'Ready', 'kind': kind}):
        frappe.throw('Select a ready file of the same type to replace.')
    if replaces and frappe.db.exists(FILE, {'replaces': replaces, 'status': 'Uploading'}):
        frappe.throw('Resume or cancel the pending replacement before replacing this file again.')
    imported = import_data(doc)
    source_file = None
    if data.get('import_source_id') and (not imported or imported['course']['source_id'] != data['import_source_id']):
        frappe.throw('XML source does not match this resource. / XML 来源与课程不一致。')
    if imported and (not imported.get('complete') or data.get('import_source_id')):
        source_file = next((item for item in imported['course']['files'] if item['filename'] == data['filename']), None)
        if replaces or not source_file or source_file['size'] != size:
            frappe.throw('Finish the original XML attachments first. / 请先完成原始 XML 附件上传。')
        existing_source = frappe.db.get_value(FILE, {'resource': doc.name, 'filename': data['filename'], 'size_bytes': size, 'status': ['in', ['Uploading', 'Ready']]}, 'name')
        if existing_source:
            source_upload = frappe.get_doc(FILE, existing_source)
            return {'file': source_upload.name, 'status': source_upload.status, 'part_size': PART_SIZE}
    active_files = frappe.db.count(FILE, {'resource': doc.name, 'status': ['in', ['Ready', 'Uploading']]})
    if active_files - bool(replaces) >= MAX_FILES:
        frappe.throw('A resource can contain at most 100 files.')
    file = frappe.get_doc(dict(doctype=FILE, resource=doc.name, filename=data['filename'], label=source_file['label'] if source_file else data['filename'], size_bytes=size, kind=kind, mime=mime, object_key=f'teaching/{doc.name}/{uuid.uuid4().hex}', request_id=data['request_id'], last_modified=str(data.get('last_modified') or ''), replaces=replaces, status='Uploading', sort_order=source_file['order'] if source_file else frappe.db.count(FILE, {'resource': doc.name})))
    file.insert(ignore_permissions=True)
    # Persist identity before contacting storage, so failed transactions never lose object ownership.
    frappe.db.commit()
    _, file = file_lock(file.name, teacher)
    try:
        file.upload_id = storage.start(file.object_key, mime, file.name)
        file.save(ignore_permissions=True)
        audit(doc, 'Upload started: ' + file.filename)
        frappe.db.commit()
    except Exception:
        frappe.db.rollback()
        raise
    return {'file': file.name, 'status': file.status, 'part_size': PART_SIZE}


def upload_state(name, number=None, teacher=None):
    require_uploader(teacher)
    _, file = file_lock(name, teacher)
    if file.status == 'Ready':
        return {'status': 'Ready', 'parts': [], 'part_size': PART_SIZE}
    if file.status != 'Uploading':
        frappe.throw('This upload is no longer active.')
    if not file.upload_id:
        file.upload_id = storage.start(file.object_key, file.mime, file.name)
        file.save(ignore_permissions=True)
        frappe.db.commit()
    if number is not None:
        number = cint(number)
        if not 1 <= number <= part_count(file.size_bytes):
            frappe.throw('Invalid part number.')
        file.db_set('modified', now_datetime(), update_modified=False)
        return {'url': storage.part_url(file.object_key, file.upload_id, number)}
    try:
        rows = storage.parts(file.object_key, file.upload_id)
    except Exception as exc:
        if not storage.absent(exc, 'NoSuchUpload'):
            raise
        # Complete may have succeeded even if its response was lost. Never restart it blindly.
        info = storage.head(file.object_key)
        if int(info['ContentLength']) != int(file.size_bytes) or info.get('Metadata', {}).get('qas-file') != file.name:
            frappe.throw('Stored file verification failed.')
        return {'status': 'Verifying', 'parts': [], 'part_size': PART_SIZE}
    return {'status': file.status, 'parts': [{'number': r['PartNumber'], 'size': r['Size']} for r in rows], 'part_size': PART_SIZE}


def complete_upload(name, teacher=None):
    require_uploader(teacher)
    doc, file = file_lock(name, teacher)
    if file.status == 'Ready':
        return upload_result(doc, teacher)
    if file.status != 'Uploading' or not file.upload_id:
        frappe.throw('Upload is not ready to complete.')
    try:
        rows = storage.parts(file.object_key, file.upload_id)
        validate_parts(rows, file.size_bytes)
        storage.finish(file.object_key, file.upload_id, rows)
    except Exception as exc:
        if not storage.absent(exc, 'NoSuchUpload'):
            raise
    info = storage.head(file.object_key)
    if int(info['ContentLength']) != int(file.size_bytes) or info.get('Metadata', {}).get('qas-file') != file.name or info.get('ContentType') != file.mime:
        frappe.throw('Stored file verification failed. The file has not been published.')
    if file.replaces:
        old = frappe.get_doc(FILE, file.replaces)
        if old.resource != doc.name or old.status != 'Ready':
            frappe.throw('The original file changed. Cancel this upload and reload.')
        file.sort_order = old.sort_order
        file.is_visible = old.is_visible
        old.status = 'Retired'
        old.save(ignore_permissions=True)
    file.status = 'Ready'
    file.replaces = ''
    file.upload_id = ''
    file.save(ignore_permissions=True)
    mark_import_complete(doc)
    doc.save(ignore_permissions=True)
    audit(doc, 'File ready: ' + file.filename)
    if getattr(file, 'kind', None) == 'ppt':
        from qas_custom.services.teaching_resource_previews import queue
        queue(file)
    return upload_result(doc, teacher)


def cancel_upload(name, teacher=None):
    require_uploader(teacher)
    doc, file = file_lock(name, teacher)
    if file.status != 'Uploading':
        frappe.throw('Only incomplete uploads can be cancelled.')
    if file.upload_id:
        storage.abort(file.object_key, file.upload_id)
    storage.delete(file.object_key)
    file.status = 'Cancelled'
    file.upload_id = ''
    file.save(ignore_permissions=True)
    doc.save(ignore_permissions=True)
    audit(doc, 'Upload cancelled: ' + file.filename)
    return upload_result(doc, teacher)


def cleanup_metadata(data):
    # Keep older admin pages safe while the replacement UI deploys.
    return _delete_selected_files(data, metadata_only=True)


def delete_files(data):
    return _delete_selected_files(data)


def _delete_selected_files(data, metadata_only=False):
    require_user(True)
    data = payload(data)
    names = data.get('files')
    confirmation = 'DELETE METADATA' if metadata_only else 'DELETE FILES'
    if data.get('confirmation') != confirmation or not isinstance(names, list) or not 1 <= len(names) <= MAX_FILES or any(not isinstance(name, str) or not name for name in names):
        frappe.throw('Confirm the specific selected files before deletion.')
    doc = lock_resource(data['resource'], data['modified'])
    require_editable(doc)
    targets = [frappe.get_doc(FILE, name) for name in dict.fromkeys(names)]
    # Validate the complete selection before changing state or deleting any objects.
    for file in targets:
        if file.resource != doc.name or file.status not in ('Ready', 'Uploading'):
            frappe.throw('Only current files belonging to this resource can be deleted.')
        if metadata_only and (not is_metadata_file(file.filename) or not 0 < float(file.size_bytes or 0) <= 65536):
            frappe.throw('Cleanup only accepts system metadata files up to 64 KiB in this resource.')
    if frappe.db.exists(FILE, {'replaces': ['in', [file.name for file in targets]], 'status': 'Uploading', 'name': ['not in', [file.name for file in targets]]}):
        frappe.throw('Finish or cancel pending replacements before deleting these files.')
    for file in targets:
        file.status = 'Retired'
        file.replaces = ''
        file.save(ignore_permissions=True)
    unpublished = False
    if doc.status == 'Published' and not frappe.db.exists(FILE, {'resource': doc.name, 'status': 'Ready', 'name': ['not in', [file.name for file in targets]]}):
        doc.status = 'Draft'
        unpublished = True
    doc.save(ignore_permissions=True)
    audit(doc, 'File deletion requested: ' + ', '.join(file.filename for file in targets))
    # Persist retryable state before cloud calls; the existing hourly job retries failures.
    frappe.db.commit()
    pending = 0
    for file in targets:
        try:
            cleanup_file(file.name)
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            pending += 1
            frappe.log_error(title='Teaching file deletion needs retry', message='File: ' + file.name)
    result = detail(doc.name, True)
    result['file_deletion'] = {'deleted': len(targets) - pending, 'pending': pending, 'unpublished': unpublished}
    if metadata_only:
        result['metadata_cleanup'] = {'deleted': len(targets) - pending, 'pending': pending}
    return result


def edit_files(data):
    require_user(True)
    data = payload(data)
    doc = lock_resource(data['resource'], data['modified'])
    require_editable(doc)
    rows = data.get('files', [])
    if not isinstance(rows, list) or len(rows) > MAX_FILES:
        frappe.throw('Invalid file list.')
    for index, row in enumerate(rows):
        if not frappe.db.exists(FILE, {'name': row.get('name'), 'resource': doc.name, 'status': 'Ready'}):
            frappe.throw('Reload the file list before editing.')
        frappe.db.set_value(FILE, row['name'], {'label': text(row.get('label'), 200, True), 'sort_order': index})
    doc.save(ignore_permissions=True)
    audit(doc, 'File names and order updated.')
    return detail(doc.name, True)


def file_link(name, admin=False):
    context = require_user(admin, allow_support=not admin)
    file = frappe.get_doc(FILE, name)
    if file.status != 'Ready' or (not admin and not file.is_visible):
        frappe.throw('This file is unavailable.', frappe.PermissionError)
    lifetime = 900 if admin else teacher_access(file.resource, teacher_name(allow_support=True))[1]
    if context:
        remaining = int((get_datetime(context['expires_at']) - now_datetime()).total_seconds()) if context.get('expires_at') else 0
        lifetime = min(lifetime, remaining)
        if lifetime <= 0:
            frappe.throw('This support view link has expired.', frappe.PermissionError)
    if admin and frappe.db.get_value(RESOURCE, file.resource, 'status') == 'Deleting':
        frappe.throw('Deletion is in progress.')
    return {'url': storage.get_url(file.object_key, file.filename, file.kind == 'video', lifetime), 'expires_in': lifetime, 'kind': file.kind}


def cleanup_file(name):
    # Lock parent first, like all user mutations, to avoid a deletion/upload deadlock.
    resource = frappe.db.get_value(FILE, name, 'resource')
    if not resource:
        return
    lock_resource(resource)
    file = frappe.get_doc(FILE, name)
    if file.status == 'Uploading' and get_datetime(file.modified) >= get_datetime(add_days(now_datetime(), -7)):
        return
    if file.status not in ('Retired', 'Deleting', 'Cancelled', 'Uploading'):
        return
    if file.upload_id:
        storage.abort(file.object_key, file.upload_id)
    if file.kind == 'ppt':
        from qas_custom.services.teaching_resource_previews import object_key
        storage.delete(object_key(file))
    storage.delete(file.object_key)
    frappe.delete_doc(FILE, name, ignore_permissions=True)


def cleanup_resource(name):
    doc = lock_resource(name)
    if doc.status != 'Deleting':
        return
    # Pending replacements may still link to the original; all files are being deleted together.
    frappe.db.sql('UPDATE `tabTeaching Resource File` SET replaces=NULL WHERE resource=%s', (name,))
    for file in frappe.get_all(FILE, filters={'resource': name}, pluck='name', limit_page_length=0):
        frappe.db.set_value(FILE, file, 'status', 'Deleting')
        cleanup_file(file)
    for doctype in (ASSIGN, GRANT, TAG_LINK):
        for child in frappe.get_all(doctype, filters={'resource': name}, pluck='name', limit_page_length=0):
            frappe.delete_doc(doctype, child, ignore_permissions=True)
    doc.status = 'Deleted'
    # Release the unique source ID so a corrected course folder can be imported again.
    doc.import_id = None
    doc.import_data = None
    doc.save(ignore_permissions=True)
    audit(doc, 'All files permanently deleted; minimal resource record retained for audit.')


def cleanup():
    if not enabled():
        return
    jobs = [(cleanup_resource, r) for r in frappe.get_all(RESOURCE, filters={'status': 'Deleting'}, pluck='name', limit_page_length=50)]
    jobs += [(cleanup_file, r) for r in frappe.get_all(FILE, filters={'status': ['in', ['Retired', 'Cancelled']]}, pluck='name', limit_page_length=100)]
    jobs += [(cleanup_file, r) for r in frappe.get_all(FILE, filters={'status': 'Uploading', 'modified': ['<', add_days(now_datetime(), -7)]}, pluck='name', limit_page_length=100)]
    for function, name in jobs:
        try:
            function(name)
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            # Avoid logging provider exception messages, which can contain signed request URLs.
            frappe.log_error(title='Teaching resource cleanup needs retry', message=f'{function.__name__}: {name}')


def teacher_options():
    teacher = teacher_name(allow_support=True)
    params = {}
    scope = scope_sql(teacher, params)
    rows = frappe.db.sql(f"""SELECT DISTINCT a.term,a.campus,a.course FROM `tabTeaching Resource Assignment` a
        JOIN `tabTeaching Resource` r ON r.name=a.resource WHERE r.status='Published' AND {scope}""", params, as_dict=True)
    return {key: sorted({row[key] for row in rows}) for key in ('term', 'campus', 'course')}


def import_data(doc):
    value = getattr(doc, 'import_data', None)
    return json.loads(value) if value else None


def import_draft(data):
    require_user(True)
    data = payload(data)
    from qas_custom.services.teaching_resource_import import parse_course_xml
    try:
        course = parse_course_xml(data.get('xml'), data.get('files'))
    except ValueError as exc:
        frappe.throw(str(exc))
    existing = frappe.db.get_value(RESOURCE, {'import_id': course['source_id']}, 'name')
    if existing:
        doc = lock_resource(existing)
        if doc.status != 'Draft':
            frappe.throw('This XML course already exists and is not a Draft. / 此课程已存在且不是草稿，请在资源库查看。')
        stored = import_data(doc)
        if not stored or stored['course'] != course:
            frappe.throw('This course ID has different XML metadata. Review the existing draft. / 相同课程 ID 的 XML 已改变，请审阅已有草稿。')
        result = detail(doc.name, True)
        result['import_resumed'] = True
        return result
    result = save({key: course[key] for key in ('title', 'summary', 'admin_note', 'tags')})
    doc = lock_resource(result['name'])
    doc.import_id = course['source_id']
    doc.import_data = json.dumps({'course': course, 'complete': False}, ensure_ascii=False)
    doc.save(ignore_permissions=True)
    audit(doc, 'XML draft imported: ' + course['source_id'])
    return detail(doc.name, True)


def mark_import_complete(doc):
    imported = import_data(doc)
    if not imported or imported.get('complete'):
        return
    ready = frappe.get_all(FILE, filters={'resource': doc.name, 'status': 'Ready'},
                           fields=['filename', 'size_bytes'], limit_page_length=0)
    available = {(row.filename, int(row.size_bytes)) for row in ready}
    if all((item['filename'], item['size']) in available for item in imported['course']['files']):
        imported['complete'] = True
        doc.import_data = json.dumps(imported, ensure_ascii=False)
