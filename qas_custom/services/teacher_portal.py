from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import json
import mimetypes
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from qas_custom.services.class_media_storage import read_media
from qas_custom.services.term_media import annotate_media, assert_media_available

import frappe
from qas_custom.services.session_schedule import session_timeslot
from frappe import _
from frappe.utils import add_days, cint, get_time, getdate, now_datetime, today
from frappe.utils.file_manager import save_file

from qas_custom.services.attendance import update_attendance_status
from qas_custom.services.class_attendance import ATTENDANCE_DOCTYPE, get_attendance_entries
from qas_custom.services.display_labels import get_makeup_voucher_label, get_student_display_name
from qas_custom.services.support_view import get_support_view_teacher, get_support_view_token, reject_support_view_write


BRISBANE_ZONE = ZoneInfo("Australia/Brisbane")
TEACHER_ATTENDANCE_LOOKBACK_DAYS = 7
TEACHER_UPCOMING_WINDOW_DAYS = 14
CLOSED_TERM_STATUSES = {"Completed", "Archived"}
UNMARKED_ATTENDANCE_STATUSES = {"", "To be started"}
WEEKLY_TIMESLOT_FIELDS = [
    "name",
    "term",
    "course",
    "campus",
    "classroom",
    "teacher",
    "day_of_week",
    "start_time",
    "end_time",
]
SPECIAL_ENROLLMENT_TYPES = {"Trial", "Makeup", "Pay-as-you-go"}
NON_ATTENDING_ATTENDANCE_STATUSES = {"Cancelled", "Leave"}
TEACHER_BLOCKED_ATTENDANCE_STATUSES = {"Cancelled", "Leave"}
MAX_PHOTO_UPLOADS = 12
PHOTO_POST_PREVIEW_LIMIT = 6
MAX_VIDEO_UPLOAD_BYTES = 100 * 1024 * 1024
VALID_VIDEO_EXTENSIONS = (".mp4", ".mov", ".webm")
VALID_VIDEO_MIME_TYPES = {"video/mp4", "video/quicktime", "video/webm"}


def get_teacher_me_data():
    teacher = _require_teacher()
    return {
        "teacher": _build_teacher_payload(teacher),
    }


def get_teacher_csrf_token_data():
    _require_teacher()
    return {
        "csrf_token": frappe.sessions.get_csrf_token(),
    }


def get_teacher_sessions_data(from_date=None, to_date=None, view=None):
    teacher = _require_teacher()
    now_brisbane = _brisbane_now()
    today_brisbane = now_brisbane.date()
    is_past_view = (view or "").strip() == "past_7"

    if is_past_view:
        start_date = getdate(add_days(today_brisbane, -TEACHER_ATTENDANCE_LOOKBACK_DAYS))
        end_date = today_brisbane
    else:
        start_date = getdate(from_date or today_brisbane)
        end_date = getdate(to_date or add_days(start_date, TEACHER_UPCOMING_WINDOW_DAYS))

    timeslot_rows = _get_teacher_timeslots(teacher.name)
    timeslot_map = {row["name"]: row for row in timeslot_rows}
    session_fields = ["name", "weekly_timeslot", "session_date", "status", "teacher_override", "start_time", "end_time"]
    session_rows = []
    if timeslot_map:
        session_rows.extend(
            frappe.get_all(
                "Course Sessions",
                filters={
                    "weekly_timeslot": ["in", list(timeslot_map.keys())],
                    "session_date": ["between", [start_date, end_date]],
                },
                fields=session_fields,
                order_by="session_date asc, modified asc",
            )
        )
    session_rows.extend(
        frappe.get_all(
            "Course Sessions",
            filters={
                "teacher_override": teacher.name,
                "session_date": ["between", [start_date, end_date]],
            },
            fields=session_fields,
            order_by="session_date asc, modified asc",
        )
    )
    session_rows = list({row["name"]: row for row in session_rows}.values())
    override_timeslots = _get_timeslot_map([row.get("weekly_timeslot") for row in session_rows])
    timeslot_map.update(override_timeslots)
    term_status_map = _get_term_status_map([row.get("term") for row in timeslot_map.values()])

    eligible_sessions = []
    for session in session_rows:
        if (session.get("status") or "").strip() == "Cancelled":
            continue
        timeslot = session_timeslot(session, timeslot_map.get(session.get("weekly_timeslot")))
        if not timeslot or _resolved_session_teacher(session, timeslot) != teacher.name:
            continue
        if _is_term_closed(term_status_map.get(timeslot.get("term"))):
            continue
        if is_past_view and getdate(session.get("session_date")) == today_brisbane:
            if not _has_session_started_today(timeslot.get("start_time"), now_brisbane.time()):
                continue
        eligible_sessions.append((session, timeslot))

    attendance_by_session = _get_attendance_by_session([session["name"] for session, _ in eligible_sessions])
    visible_attendance_by_session = {
        session_id: _visible_attendance_rows(rows)
        for session_id, rows in attendance_by_session.items()
    }
    student_map = _get_student_map(
        [
            row.get("student")
            for rows in visible_attendance_by_session.values()
            for row in rows
            if row.get("student")
        ]
    )
    items = []
    for session, timeslot in eligible_sessions:
        attendance_rows = attendance_by_session.get(session["name"], [])
        visible_attendance_rows = visible_attendance_by_session.get(session["name"], [])
        special_counts = _count_special_students(visible_attendance_rows)
        items.append(
            {
                "id": session["name"],
                "session_id": session["name"],
                "session_date": _as_string(session.get("session_date")),
                "start_time": _as_string(timeslot.get("start_time")),
                "end_time": _as_string(timeslot.get("end_time")),
                "course": timeslot.get("course"),
                "campus": timeslot.get("campus"),
                "classroom": timeslot.get("classroom"),
                "status": session.get("status"),
                "student_count": len(visible_attendance_rows),
                "unmarked_count": _count_unmarked_rows(visible_attendance_rows),
                "leave_count": _count_leave_rows(attendance_rows),
                "special_students": special_counts,
                "special_needs_count": _count_students_with_teaching_notes(
                    visible_attendance_rows, student_map
                ),
            }
        )

    items.sort(key=_teacher_session_past_sort_key if is_past_view else _teacher_session_sort_key)
    return {"items": items}


def get_teacher_session_detail_data(course_session=None):
    teacher = _require_teacher()
    if not course_session:
        frappe.throw(_("Course session is required."))

    session = _get_owned_session(course_session, teacher.name)
    timeslot = _get_timeslot(session.get("weekly_timeslot"))
    timeslot = session_timeslot(session, timeslot)
    term_status = _get_term_status((timeslot or {}).get("term")) if timeslot else None
    attendance_editable, attendance_readonly_reason = _get_teacher_attendance_edit_state(
        session,
        term_status=term_status,
        today_date=_brisbane_now().date(),
    )
    all_attendance_rows = _get_attendance_rows([session["name"]])
    attendance_rows = _visible_attendance_rows(all_attendance_rows)
    student_map = _get_student_map([row.get("student") for row in attendance_rows if row.get("student")])
    parent_map = _get_parent_contact_map([_student_parent_id(student) for student in student_map.values()])

    students = []
    for row in sorted(attendance_rows, key=lambda item: item.get("creation") or ""):
        student_id = row.get("student")
        student = student_map.get(student_id, {})
        parent = parent_map.get(_student_parent_id(student)) or {}
        students.append(
            {
                "row_id": row.get("name"),
                "student": student_id,
                "student_name": get_student_display_name(student) or student_id,
                "teaching_notes": (student.get("teaching_notes") or "").strip(),
                "parent_name": parent.get("parent_name") or "",
                "parent_phone": parent.get("parent_phone") or "",
                "parent_email": parent.get("parent_email") or "",
                "enrollment_type": "Pay-as-you-go" if row.get("source_doctype") == "QAS PAYG Booking" else row.get("enrollment_type"),
                "status": row.get("status"),
                "comments": row.get("comments") or "",
                "makeup_voucher": row.get("makeup_voucher"),
                "makeup_voucher_label": get_makeup_voucher_label(row.get("makeup_voucher")),
                "source_doctype": row.get("source_doctype"),
                "source_document": row.get("source_document"),
                "first_class_after_transfer": bool(cint(row.get("qas_first_class_after_transfer"))),
            }
        )

    photo_posts = _get_photo_post_rows(session["name"])
    video_posts = _get_video_post_rows(session["name"])
    annotate_media(photo_posts + video_posts)

    return {
        "session": {
            "id": session["name"],
            "session_id": session["name"],
            "session_date": _as_string(session.get("session_date")),
            "start_time": _as_string(timeslot.get("start_time")) if timeslot else None,
            "end_time": _as_string(timeslot.get("end_time")) if timeslot else None,
            "course": timeslot.get("course") if timeslot else None,
            "campus": timeslot.get("campus") if timeslot else None,
            "classroom": timeslot.get("classroom") if timeslot else None,
            "status": session.get("status"),
            "student_count": len(attendance_rows),
            "unmarked_count": _count_unmarked_rows(attendance_rows),
            "leave_count": _count_leave_rows(all_attendance_rows),
            "attendance_editable": attendance_editable,
            "attendance_readonly_reason": attendance_readonly_reason,
        },
        "students": students,
        "homeworks": _get_homework_rows(session["name"]),
        "photo_posts": photo_posts,
        "video_posts": video_posts,
        "status_options": _get_attendance_status_options(),
        "special_students": _count_special_students(attendance_rows),
    }


def update_teacher_attendance_data(course_session=None, updates=None):
    reject_support_view_write()
    teacher = _require_teacher()
    payload = _get_request_json()
    course_session = course_session or payload.get("course_session")
    updates = updates if updates is not None else payload.get("updates")

    if not course_session:
        frappe.throw(_("Course session is required."))

    session = _get_owned_session(course_session, teacher.name)
    updates = _parse_attendance_updates(updates)
    if not updates:
        frappe.throw(_("No attendance updates were provided."))

    today_brisbane = _brisbane_now().date()
    initial_slot = _get_timeslot(session.get("weekly_timeslot")) if session.get("weekly_timeslot") else None
    _assert_teacher_attendance_editable(session, initial_slot, today_date=today_brisbane)

    # One request can mark several students. Acquire Student locks in a stable
    # order regardless of the payload order to avoid cross-request deadlocks.
    pending = []
    seen_rows = set()
    for update in updates:
        row_id = update.get("row_id")
        if not row_id:
            frappe.throw(_("Invalid attendance row."))
        if row_id in seen_rows:
            frappe.throw(_("Duplicate attendance row in update request."))
        seen_rows.add(row_id)
        identifiers = frappe.db.get_value(
            ATTENDANCE_DOCTYPE, row_id, ["student", "course_session"], as_dict=True,
        )
        if not identifiers or not identifiers.student or identifiers.course_session != session["name"]:
            frappe.throw(_("Invalid attendance row."))
        pending.append((identifiers.student, row_id, update))

    # Reserve every Student lock before touching any attendance row. PAYG
    # settlement can hold one Student while locking the session's active rows.
    for student in sorted({item[0] for item in pending}):
        frappe.db.sql("SELECT name FROM `tabStudent` WHERE name=%s FOR UPDATE", (student,))

    for student, row_id, update in sorted(pending, key=lambda item: (item[0], item[1])):
        def validate_mark(*, course_session, attendance_row, session, slot, row):
            if _resolved_session_teacher(session, slot) != teacher.name:
                frappe.throw(_("You do not have access to this course session."), frappe.PermissionError)
            if row is None:
                _assert_teacher_attendance_editable(session, slot, today_date=today_brisbane)
            else:
                _is_blocked_teacher_attendance_update(course_session, attendance_row, update, current=row)
        update_attendance_status(
            course_session=session["name"],
            attendance_row=row_id,
            status=update.get("status"),
            actor=frappe.session.user,
            comment=update.get("comments"),
            validate_access=validate_mark,
            expected_student=student,
        )

    frappe.db.commit()
    return get_teacher_session_detail_data(course_session=session["name"])


def publish_teacher_homework_data(course_session=None, title=None, description=None):
    reject_support_view_write()
    teacher = _require_teacher()
    payload = _get_request_json()
    course_session = course_session or payload.get("course_session")
    title = title or payload.get("title")
    description = description if description is not None else payload.get("description")

    if not course_session:
        frappe.throw(_("Course session is required."))

    title = (title or "").strip()
    if not title:
        frappe.throw(_("Homework title is required."))

    session = _get_owned_session(course_session, teacher.name)
    homework = frappe.get_doc(
        {
            "doctype": "Session Homework",
            "course_session": session["name"],
            "title": title,
            "description": (description or "").strip(),
            "status": "Published",
            "teacher": teacher.name,
            "published_at": now_datetime(),
        }
    )
    homework.insert(ignore_permissions=True)
    frappe.db.commit()

    return {
        "homework": {
            "id": homework.name,
            "title": homework.title,
            "description": homework.description or "",
            "course_session": homework.course_session,
            "status": homework.status,
            "published_at": _as_string(homework.published_at),
        }
    }


def publish_teacher_photo_post_data(course_session=None, title=None, caption=None):
    reject_support_view_write()
    teacher = _require_teacher()
    form_payload = _get_request_form()
    course_session = course_session or form_payload.get("course_session")
    title = title if title is not None else form_payload.get("title")
    caption = caption if caption is not None else form_payload.get("caption")

    if not course_session:
        frappe.throw(_("Course session is required."))

    uploads = _get_uploaded_photos()
    if not uploads:
        frappe.throw(_("At least one photo is required."))
    if len(uploads) > MAX_PHOTO_UPLOADS:
        frappe.throw(_("Please upload {0} photos or fewer at a time.").format(MAX_PHOTO_UPLOADS))

    session = _get_owned_session(course_session, teacher.name)
    photo_post = frappe.get_doc(
        {
            "doctype": "Session Photo Post",
            "course_session": session["name"],
            "title": (title or "").strip() or "Class Photos",
            "caption": (caption or "").strip(),
            "status": "Draft",
            "teacher": teacher.name,
        }
    )
    photo_post.insert(ignore_permissions=True)

    for upload in uploads:
        _validate_uploaded_photo(upload)
        file_doc = save_file(
            _get_upload_filename(upload),
            _read_uploaded_file(upload),
            "Session Photo Post",
            photo_post.name,
            is_private=1,
        )
        photo_post.append("photos", {"image": file_doc.file_url})

    photo_post.status = "Published"
    photo_post.posted_at = now_datetime()
    photo_post.save(ignore_permissions=True)
    frappe.db.commit()

    return {
        "photo_post": _build_photo_post_payload(
            photo_post.name,
            photo_post.title,
            photo_post.caption,
            photo_post.status,
            photo_post.posted_at,
            len(photo_post.photos or []),
            _build_photo_previews_from_doc(photo_post),
        )
    }


def get_teacher_photo_content_data(photo_post=None, photo_idx=None):
    teacher = _require_teacher()
    if not photo_post:
        frappe.throw(_("Photo post is required."))

    photo_post_doc = frappe.get_doc("Session Photo Post", photo_post)
    _get_owned_session(photo_post_doc.get("course_session"), teacher.name)

    target_idx = cint(photo_idx)
    if target_idx <= 0:
        raise frappe.PermissionError

    assert_media_available(photo_post_doc.name, "photo", target_idx)
    photo_row = next((row for row in photo_post_doc.photos or [] if cint(row.idx) == target_idx), None)
    if not photo_row or not getattr(photo_row, "image", None):
        raise frappe.DoesNotExistError

    file_doc_name = frappe.db.get_value("File", {"file_url": photo_row.image}, "name")
    if not file_doc_name:
        raise frappe.DoesNotExistError

    file_doc = frappe.get_doc("File", file_doc_name)
    content = read_media(file_doc)
    filename = file_doc.file_name or photo_row.image.rsplit("/", 1)[-1]
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"

    return {
        "filename": filename,
        "content": content,
        "content_type": content_type,
    }


def publish_teacher_video_post_data(course_session=None, title=None, caption=None):
    reject_support_view_write()
    teacher = _require_teacher()
    form_payload = _get_request_form()
    course_session = course_session or form_payload.get("course_session")
    title = title if title is not None else form_payload.get("title")
    caption = caption if caption is not None else form_payload.get("caption")

    if not course_session:
        frappe.throw(_("Course session is required."))

    upload = _get_uploaded_video()
    if not upload:
        frappe.throw(_("A video file is required."))

    _validate_uploaded_video(upload)
    content = _read_uploaded_file(upload, "video")
    if len(content) > MAX_VIDEO_UPLOAD_BYTES:
        frappe.throw(_("Please upload a video smaller than 100 MB."))

    session = _get_owned_session(course_session, teacher.name)
    video_post = frappe.get_doc(
        {
            "doctype": "Session Video Post",
            "course_session": session["name"],
            "title": (title or "").strip() or "Class Video",
            "caption": (caption or "").strip(),
            "status": "Draft",
            "teacher": teacher.name,
        }
    )
    video_post.insert(ignore_permissions=True)

    file_doc = save_file(
        _get_upload_filename(upload, "class-video.mp4"),
        content,
        "Session Video Post",
        video_post.name,
        is_private=1,
    )

    video_post.video = file_doc.file_url
    video_post.file_name = file_doc.file_name or _get_upload_filename(upload, "class-video.mp4")
    video_post.file_size = len(content)
    video_post.mime_type = (
        getattr(upload, "mimetype", None)
        or getattr(upload, "content_type", None)
        or ""
    )
    video_post.status = "Published"
    video_post.posted_at = now_datetime()
    video_post.save(ignore_permissions=True)
    frappe.db.commit()

    return {
        "video_post": _build_video_post_payload(
            video_post.name,
            video_post.title,
            video_post.caption,
            video_post.status,
            video_post.posted_at,
            video_post.file_name,
            video_post.file_size,
        )
    }


def get_teacher_video_content_data(video_post=None, download=False):
    teacher = _require_teacher()
    if not video_post:
        frappe.throw(_("Video post is required."))

    video_post_doc = frappe.get_doc("Session Video Post", video_post)
    _get_owned_session(video_post_doc.get("course_session"), teacher.name)

    assert_media_available(video_post_doc.name, "video")
    if not video_post_doc.video:
        raise frappe.DoesNotExistError

    file_doc_name = frappe.db.get_value("File", {"file_url": video_post_doc.video}, "name")
    if not file_doc_name:
        raise frappe.DoesNotExistError

    file_doc = frappe.get_doc("File", file_doc_name)
    content = read_media(file_doc)
    filename = file_doc.file_name or video_post_doc.file_name or video_post_doc.video.rsplit("/", 1)[-1]
    content_type = video_post_doc.mime_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"

    return {
        "filename": filename,
        "content": content,
        "content_type": content_type,
        "display_content_as": "attachment" if cint(download) else "inline",
    }


def _require_teacher():
    support_teacher = get_support_view_teacher()
    if support_teacher:
        return support_teacher
    if frappe.session.user == "Guest":
        frappe.throw(_("Login required."), frappe.PermissionError)

    teacher_rows = frappe.get_all(
        "Teacher",
        filters={"user": frappe.session.user},
        fields=["name"],
        order_by="modified desc",
    )
    if not teacher_rows:
        frappe.throw(_("No Teacher record is linked to this account."), frappe.PermissionError)

    teacher_name = _resolve_teacher_name([row["name"] for row in teacher_rows])
    return frappe.get_cached_doc("Teacher", teacher_name)


def _resolve_teacher_name(teacher_names: list[str]):
    if len(teacher_names) == 1:
        return teacher_names[0]

    assigned_teacher_names = [
        teacher_name
        for teacher_name in teacher_names
        if frappe.db.exists("Weekly Timeslot", {"teacher": teacher_name})
    ]
    if len(assigned_teacher_names) == 1:
        return assigned_teacher_names[0]

    frappe.throw(
        _("Multiple Teacher records are linked to this account. Please ask an administrator to keep only one active teacher profile."),
        frappe.PermissionError,
    )


def _build_teacher_payload(teacher):
    return {
        "id": teacher.name,
        "name": teacher.get("teacher_name") or teacher.name,
        "user": teacher.get("user"),
    }


def _brisbane_now() -> datetime:
    return datetime.now(BRISBANE_ZONE)


def _has_session_started_today(start_time, current_time) -> bool:
    if start_time in (None, ""):
        return True
    try:
        return get_time(start_time) <= current_time
    except (TypeError, ValueError):
        return True


def _get_term_status_map(term_names):
    names = sorted({str(name).strip() for name in term_names if name and str(name).strip()})
    if not names:
        return {}
    rows = frappe.get_all(
        "Term",
        filters={"name": ["in", names]},
        fields=["name", "status"],
        limit_page_length=0,
    )
    return {row["name"]: (row.get("status") or "").strip() for row in rows}


def _get_term_status(term_name: str | None):
    if not term_name:
        return None
    status = frappe.db.get_value("Term", term_name, "status")
    return (status or "").strip() or None


def _is_term_closed(term_status: str | None) -> bool:
    return (term_status or "").strip() in CLOSED_TERM_STATUSES


def _get_teacher_attendance_edit_state(session, term_status=None, today_date=None):
    if (session.get("status") or "").strip() == "Cancelled":
        return False, _("This class session was cancelled.")
    if _is_term_closed(term_status):
        return False, _("This term is closed. Please ask an administrator to update attendance.")

    if "session_date" not in session:
        return True, ""

    raw_date = session.get("session_date")
    if not raw_date:
        return False, _("This class session does not have a valid date.")

    session_date = getdate(raw_date)
    current_date = getdate(today_date or _brisbane_now().date())
    earliest_date = getdate(add_days(current_date, -TEACHER_ATTENDANCE_LOOKBACK_DAYS))

    if session_date > current_date:
        return False, _("Attendance can be marked on the class day or within 7 days after class.")
    if session_date < earliest_date:
        return False, _(
            "Attendance can only be updated within 7 days after the class. Please ask an administrator for older changes."
        )
    return True, ""


def _assert_teacher_attendance_editable(session, timeslot=None, today_date=None):
    term_name = (timeslot or {}).get("term")
    term_status = _get_term_status(term_name) if term_name else None
    editable, reason = _get_teacher_attendance_edit_state(
        session,
        term_status=term_status,
        today_date=today_date,
    )
    if not editable:
        frappe.throw(reason)


def _get_teacher_timeslots(teacher_name: str):
    return frappe.get_all(
        "Weekly Timeslot",
        filters={"teacher": teacher_name},
        fields=WEEKLY_TIMESLOT_FIELDS,
        order_by="day_of_week asc, start_time asc",
    )


def _get_timeslot(timeslot_name: str | None):
    if not timeslot_name:
        return None

    return frappe.db.get_value(
        "Weekly Timeslot",
        timeslot_name,
        WEEKLY_TIMESLOT_FIELDS,
        as_dict=True,
    )


def _get_timeslot_map(timeslot_names):
    timeslot_names = sorted({name for name in timeslot_names if name})
    if not timeslot_names:
        return {}
    rows = frappe.get_all(
        "Weekly Timeslot",
        filters={"name": ["in", timeslot_names]},
        fields=WEEKLY_TIMESLOT_FIELDS,
        limit_page_length=0,
    )
    return {row.get("name"): row for row in rows}


def _resolved_session_teacher(session, timeslot):
    return session.get("teacher_override") or (timeslot or {}).get("teacher")


def _teacher_session_sort_key(item):
    time_key = (1, 0)
    start_time = item.get("start_time")
    if start_time:
        try:
            parsed_time = get_time(start_time)
            time_key = (0, parsed_time.hour * 3600 + parsed_time.minute * 60 + parsed_time.second)
        except (TypeError, ValueError):
            pass
    return (
        str(item.get("session_date") or "9999-12-31"),
        *time_key,
        str(item.get("id") or item.get("session_id") or "").casefold(),
    )


def _teacher_session_past_sort_key(item):
    date_ordinal = 0
    raw_date = item.get("session_date")
    if raw_date:
        try:
            date_ordinal = getdate(raw_date).toordinal()
        except (TypeError, ValueError):
            date_ordinal = 0

    time_key = (1, 0)
    start_time = item.get("start_time")
    if start_time:
        try:
            parsed_time = get_time(start_time)
            time_key = (0, -(parsed_time.hour * 3600 + parsed_time.minute * 60 + parsed_time.second))
        except (TypeError, ValueError):
            pass
    return (
        -date_ordinal,
        *time_key,
        str(item.get("id") or item.get("session_id") or "").casefold(),
    )


def _get_owned_session(course_session: str, teacher_name: str):
    session = frappe.db.get_value(
        "Course Sessions",
        course_session,
        ["name", "weekly_timeslot", "session_date", "status", "teacher_override", "start_time", "end_time"],
        as_dict=True,
    )
    if not session:
        frappe.throw(_("Course session was not found."))

    timeslot = _get_timeslot(session.get("weekly_timeslot"))
    if not timeslot or _resolved_session_teacher(session, timeslot) != teacher_name:
        frappe.throw(_("You do not have access to this course session."), frappe.PermissionError)

    return session


def _get_attendance_rows(session_ids: list[str]):
    if not session_ids:
        return []

    fields = _safe_fields(
        ATTENDANCE_DOCTYPE,
        [
            "name",
            "course_session",
            "student",
            "enrollment_type",
            "status",
            "comments",
            "makeup_voucher",
            "source_doctype",
            "source_document",
            "qas_first_class_after_transfer",
            "marked_by",
            "marked_at",
            "previous_status",
            "creation",
        ],
    )
    return get_attendance_entries(session_ids, fields=fields)


def _get_attendance_by_session(session_ids: list[str]):
    grouped = defaultdict(list)
    for row in _get_attendance_rows(session_ids):
        grouped[row.get("course_session")].append(row)
    return grouped


def _is_visible_attendance_row(row):
    status = (row.get("status") or "").strip()
    return status not in NON_ATTENDING_ATTENDANCE_STATUSES


def _visible_attendance_rows(attendance_rows: list[dict]):
    return [row for row in attendance_rows if _is_visible_attendance_row(row)]


def _count_leave_rows(attendance_rows: list[dict]):
    return sum(1 for row in attendance_rows if (row.get("status") or "").strip() == "Leave")


def _count_unmarked_rows(attendance_rows: list[dict]):
    return sum(
        1 for row in attendance_rows if (row.get("status") or "").strip() in UNMARKED_ATTENDANCE_STATUSES
    )


def _get_student_map(student_ids: list[str]):
    student_ids = sorted({student_id for student_id in student_ids if student_id})
    if not student_ids:
        return {}

    return {
        row["name"]: row
        for row in frappe.get_all(
            "Student",
            filters={"name": ["in", student_ids]},
            fields=_safe_fields("Student", ["name", "student_name", "student_code", "guardian", "parent", "teaching_notes"]),
        )
    }


def _student_parent_id(student):
    return student.get("guardian") or student.get("parent")


def _get_parent_contact_map(parent_ids: list[str]):
    parent_ids = sorted({parent_id for parent_id in parent_ids if parent_id})
    if not parent_ids:
        return {}

    fields = _safe_fields("Parent", ["name", "parent_name", "mobile_number", "phone", "linked_user"])
    return {
        row["name"]: {
            "parent_name": row.get("parent_name") or row.get("name"),
            "parent_phone": row.get("mobile_number") or row.get("phone") or "",
            "parent_email": _parent_contact_email(row),
        }
        for row in frappe.get_all(
            "Parent",
            filters={"name": ["in", parent_ids]},
            fields=fields,
            limit_page_length=0,
        )
    }


def _parent_contact_email(parent):
    linked_user = str(parent.get("linked_user") or "").strip()
    if not linked_user:
        return ""
    return str(frappe.db.get_value("User", linked_user, "email") or linked_user).strip()


def _safe_fields(doctype: str, candidates: list[str]):
    return [fieldname for fieldname in candidates if frappe.db.has_column(doctype, fieldname)]


def _get_homework_rows(course_session: str):
    return [
        {
            "id": row.get("name"),
            "title": row.get("title"),
            "description": row.get("description") or "",
            "status": row.get("status"),
            "published_at": _as_string(row.get("published_at")),
        }
        for row in frappe.get_all(
            "Session Homework",
            filters={"course_session": course_session},
            fields=["name", "title", "description", "status", "published_at"],
            order_by="published_at desc, creation desc",
        )
    ]


def _get_photo_post_rows(course_session: str):
    rows = frappe.get_all(
        "Session Photo Post",
        filters={"course_session": course_session},
        fields=["name", "title", "caption", "status", "posted_at"],
        order_by="posted_at desc, creation desc",
    )
    if not rows:
        return []

    photo_post_ids = [row.name for row in rows]
    photo_counts = _get_photo_counts(photo_post_ids)
    photo_previews = _get_photo_previews(photo_post_ids)
    return [
        _build_photo_post_payload(
            row.name,
            row.title,
            row.caption,
            row.status,
            row.posted_at,
            photo_counts.get(row.name, 0),
            photo_previews.get(row.name, []),
        )
        for row in rows
    ]


def _get_photo_counts(photo_post_ids: list[str]):
    if not photo_post_ids:
        return {}

    counts = defaultdict(int)
    for row in frappe.get_all(
        "Session Photo Item",
        filters={
            "parent": ["in", photo_post_ids],
            "parenttype": "Session Photo Post",
            "parentfield": "photos",
        },
        fields=["parent"],
    ):
        counts[row.parent] += 1
    return counts


def _get_photo_previews(photo_post_ids: list[str]):
    previews = defaultdict(list)
    for row in frappe.get_all(
        "Session Photo Item",
        filters={
            "parent": ["in", photo_post_ids],
            "parenttype": "Session Photo Post",
            "parentfield": "photos",
        },
        fields=["parent", "idx", "image"],
        order_by="parent asc, idx asc",
    ):
        if not row.get("image") or len(previews[row.parent]) >= PHOTO_POST_PREVIEW_LIMIT:
            continue
        previews[row.parent].append(_build_photo_preview_payload(row.parent, row.idx))
    return previews


def _build_photo_previews_from_doc(photo_post):
    return [
        _build_photo_preview_payload(photo_post.name, row.idx)
        for row in (photo_post.photos or [])[:PHOTO_POST_PREVIEW_LIMIT]
    ]


def _build_photo_preview_payload(photo_post_id, photo_idx):
    return {
        "idx": cint(photo_idx),
        "preview_url": _build_teacher_photo_url(photo_post_id, photo_idx),
    }


def _build_photo_post_payload(photo_post_id, title, caption, status, posted_at, photo_count, photos=None):
    photos = photos or []
    return {
        "id": photo_post_id,
        "type": "photo_post",
        "title": title or "Class Photos",
        "caption": caption or "",
        "status": status,
        "posted_at": _as_string(posted_at),
        "photo_count": photo_count,
        "photos": photos,
        "remaining_photo_count": max(cint(photo_count) - len(photos), 0),
    }


def _build_teacher_photo_url(photo_post_id, photo_idx):
	query = {"photo_post": photo_post_id, "photo_idx": cint(photo_idx)}
	if get_support_view_token():
		query["support_token"] = get_support_view_token()
	return (
		"/api/method/qas_custom.api.teacher_portal.teacher_portal_get_photo?"
		+ urlencode(query)
	)


def _get_video_post_rows(course_session: str):
    return [
        _build_video_post_payload(
            row.name,
            row.title,
            row.caption,
            row.status,
            row.posted_at,
            row.file_name,
            row.file_size,
        )
        for row in frappe.get_all(
            "Session Video Post",
            filters={"course_session": course_session},
            fields=["name", "title", "caption", "status", "posted_at", "file_name", "file_size"],
            order_by="posted_at desc, creation desc",
        )
    ]


def _build_video_post_payload(video_post_id, title, caption, status, posted_at, file_name=None, file_size=None):
    preview_url = _build_teacher_video_url(video_post_id)
    return {
        "id": video_post_id,
        "type": "video_post",
        "title": title or "Class Video",
        "caption": caption or "",
        "status": status,
        "posted_at": _as_string(posted_at),
        "file_name": file_name or "",
        "file_size": file_size or 0,
        "preview_url": preview_url,
        "download_url": _build_teacher_video_url(video_post_id, download=True),
    }


def _build_teacher_video_url(video_post_id, download=False):
    query = {"video_post": video_post_id}
    if download:
        query["download"] = 1
    if get_support_view_token():
        query["support_token"] = get_support_view_token()
    return (
        "/api/method/qas_custom.api.teacher_portal.teacher_portal_get_video?"
        + urlencode(query)
    )


def _count_special_students(attendance_rows: list[dict]):
    counter = Counter(row.get("enrollment_type") for row in attendance_rows)
    return {
        "trial": counter.get("Trial", 0),
        "makeup": counter.get("Makeup", 0),
        "pay_as_you_go": sum(1 for row in attendance_rows if row.get("source_doctype") == "QAS PAYG Booking" or row.get("enrollment_type") == "Pay-as-you-go"),
        "first_class_after_transfer": sum(
            bool(cint(row.get("qas_first_class_after_transfer"))) for row in attendance_rows
        ),
    }


def _count_students_with_teaching_notes(attendance_rows: list[dict], student_map: dict):
    return sum(
        bool((student_map.get(row.get("student"), {}).get("teaching_notes") or "").strip())
        for row in attendance_rows
    )


def _get_attendance_status_options():
    field = frappe.get_meta(ATTENDANCE_DOCTYPE).get_field("status")
    if not field or not field.options:
        return []

    return [
        option.strip()
        for option in field.options.splitlines()
        if option.strip() and option.strip() not in TEACHER_BLOCKED_ATTENDANCE_STATUSES
    ]


def _is_blocked_teacher_attendance_update(course_session, row_id, update, current=None):
    status = (update.get("status") or "").strip()

    if current is None:
        current = frappe.db.get_value(
            ATTENDANCE_DOCTYPE,
            {"name": row_id, "course_session": course_session},
            ["status", "comments"],
            as_dict=True,
        )
    if not current:
        return False

    current_status = (current.status or "").strip()
    current_comments = current.comments or ""
    next_comments = update.get("comments") or ""
    if current_status == status and current_comments == next_comments:
        return True

    if current_status in TEACHER_BLOCKED_ATTENDANCE_STATUSES:
        frappe.throw(_("Teachers cannot change attendance marked as {0}.").format(current_status))
    if status in TEACHER_BLOCKED_ATTENDANCE_STATUSES:
        frappe.throw(_("Teachers cannot mark attendance as {0}.").format(status))

    return False


def _parse_attendance_updates(updates):
    if isinstance(updates, str):
        updates = updates.strip()
        if not updates:
            return []
        try:
            updates = json.loads(updates)
        except json.JSONDecodeError:
            frappe.throw(_("Attendance updates must be valid JSON."))

    if isinstance(updates, dict):
        updates = updates.get("updates")

    if not isinstance(updates, list):
        frappe.throw(_("Attendance updates must be a list."))

    return [update for update in updates if isinstance(update, dict)]


def _get_request_json():
    request = getattr(frappe.local, "request", None)
    if not request:
        return {}

    try:
        payload = request.get_json(silent=True) or {}
    except Exception:
        return {}

    return payload if isinstance(payload, dict) else {}


def _get_request_form():
    request = getattr(frappe.local, "request", None)
    form = getattr(request, "form", None) if request else None
    if not form:
        return {}
    return dict(form)


def _get_uploaded_photos():
    request = getattr(frappe.local, "request", None)
    files = getattr(request, "files", None) if request else None
    if not files:
        return []

    uploads = []
    if hasattr(files, "getlist"):
        uploads.extend(files.getlist("photos"))
        uploads.extend(files.getlist("photo"))

    if not uploads:
        uploads.extend(list(files.values()))

    return [upload for upload in uploads if upload and _get_upload_filename(upload)]


def _get_uploaded_video():
    request = getattr(frappe.local, "request", None)
    files = getattr(request, "files", None) if request else None
    if not files:
        return None

    if hasattr(files, "getlist"):
        for fieldname in ("video", "videos"):
            uploads = [upload for upload in files.getlist(fieldname) if upload]
            if uploads:
                return uploads[0]

    for upload in files.values():
        if upload:
            return upload

    return None


def _validate_uploaded_photo(upload):
    mimetype = (getattr(upload, "mimetype", None) or getattr(upload, "content_type", None) or "").lower()
    filename = _get_upload_filename(upload).lower()
    valid_extension = filename.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif"))
    if not mimetype.startswith("image/") and not valid_extension:
        frappe.throw(_("Only image files can be uploaded."))


def _validate_uploaded_video(upload):
    mimetype = (getattr(upload, "mimetype", None) or getattr(upload, "content_type", None) or "").lower()
    filename = _get_upload_filename(upload, "class-video.mp4").lower()
    valid_extension = filename.endswith(VALID_VIDEO_EXTENSIONS)
    valid_mimetype = mimetype in VALID_VIDEO_MIME_TYPES or mimetype.startswith("video/")
    if not valid_mimetype and not valid_extension:
        frappe.throw(_("Only MP4, MOV, or WebM video files can be uploaded."))


def _get_upload_filename(upload, fallback="class-photo.jpg"):
    return (getattr(upload, "filename", None) or fallback).strip()


def _read_uploaded_file(upload, label="photo"):
    if hasattr(upload, "stream") and upload.stream:
        content = upload.stream.read()
    elif hasattr(upload, "read"):
        content = upload.read()
    else:
        frappe.throw(_("Could not read uploaded {0}.").format(label))

    if not content:
        frappe.throw(_("Uploaded {0} is empty.").format(label))
    return content


def _as_string(value):
    if value is None:
        return None
    return str(value)
