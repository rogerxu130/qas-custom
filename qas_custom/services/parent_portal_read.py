from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from qas_custom.services.term_lifecycle import open_enrollment_or_filters
import frappe
from qas_custom.services.session_schedule import session_timeslot
from qas_custom.modules.makeup.eligibility import is_makeup_booking_row
from frappe.utils import getdate, get_time, now_datetime, today

from qas_custom.modules.billing.invoice_gst import invoice_gst_context
from qas_custom.modules.billing.invoice_settings import get_invoice_payment_context, get_invoice_settings
from qas_custom.modules.billing.presentation import (
    build_parent_invoice_adjustment,
    build_parent_invoice_item,
    is_parent_invoice_adjustment,
)
from qas_custom.modules.billing.store_credit import (
    get_invoice_payable_amount,
    get_invoice_store_credit_applied,
    get_invoice_total_amount,
)
from qas_custom.modules.course_schedule.queries import (
    get_teacher_name_map as _get_teacher_name_map,
    get_weekly_timeslot_map as _get_weekly_timeslot_map,
)
from qas_custom.modules.notifications import parent_portal_invoice_link
from qas_custom.services.display_labels import get_makeup_voucher_label, get_student_display_name
from qas_custom.services.support_view import get_support_view_parent


def _require_parent():
    support_parent = get_support_view_parent()
    if support_parent:
        return support_parent
    if frappe.session.user == "Guest":
        frappe.throw("Login required.", frappe.PermissionError)

    parent_name = frappe.db.get_value("Parent", {"linked_user": frappe.session.user}, "name")
    if not parent_name:
        frappe.throw("No parent record is linked to this account.", frappe.PermissionError)

    return frappe.get_cached_doc("Parent", parent_name)


def _get_parent_students(parent_name: str):
    fields = ["name", "student_name", "age", "status"]
    if frappe.db.has_column("Student", "student_code"):
        fields.append("student_code")
    return frappe.get_all(
        "Student",
        filters={"guardian": parent_name},
        fields=fields,
        order_by="student_name asc",
    )


def _validate_student_filter(student: str | None, students: list[dict]) -> str | None:
    if not student:
        return None

    allowed = {row["name"] for row in students}
    if student not in allowed:
        frappe.throw("This student is not linked to the current parent account.", frappe.PermissionError)
    return student


def get_parent_schedule_data(student=None):
    parent = _require_parent()
    students = _get_parent_students(parent.name)
    selected_student = _validate_student_filter(student, students)

    student_names = [selected_student] if selected_student else [row["name"] for row in students]
    if not student_names:
      return {"sessions": []}

    attendance_rows = frappe.get_all(
        "Class Attendance Entry",
        filters={"student": ["in", student_names], "status": ["!=", "Cancelled"]},
        fields=["course_session", "student", "enrollment_type", "status", "source_doctype", "source_document", "makeup_voucher"],
    )

    if not attendance_rows:
        return {"sessions": []}

    attendance_rows = _filter_parent_visible_attendance_rows(attendance_rows)
    if not attendance_rows:
        return {"sessions": []}

    attendance_by_session_student = {
        (row["course_session"], row["student"]): row.get("status") for row in attendance_rows
    }
    session_ids = sorted({row["course_session"] for row in attendance_rows})

    session_rows = frappe.get_all(
        "Course Sessions",
        filters={"name": ["in", session_ids], "session_date": [">=", today()], "status": ["!=", "Cancelled"]},
        fields=["name", "weekly_timeslot", "session_date", "status", "start_time", "end_time"],
        order_by="session_date asc, modified asc",
    )

    timeslot_map = _get_weekly_timeslot_map(
        [row["weekly_timeslot"] for row in session_rows if row.get("weekly_timeslot")]
    )
    active_enrollment_pairs = _active_enrollment_pairs(
        student_names,
        [row["weekly_timeslot"] for row in session_rows if row.get("weekly_timeslot")],
    )
    teacher_map = _get_teacher_name_map(
        [row["teacher"] for row in timeslot_map.values() if row.get("teacher")]
    )

    sessions = []
    for session_row in session_rows:
        timeslot = session_timeslot(session_row, timeslot_map.get(session_row.get("weekly_timeslot")))
        if not timeslot:
            continue

        matching_rows = [
            row for row in attendance_rows if row["course_session"] == session_row["name"]
        ]
        for attendance_row in matching_rows:
            student_name = attendance_row["student"]
            if selected_student and student_name != selected_student:
                continue
            if _is_full_term_attendance(attendance_row) and (student_name, session_row.get("weekly_timeslot")) not in active_enrollment_pairs:
                continue

            sessions.append(
                {
                    "session_id": session_row["name"],
                    "student": student_name,
                    "course": timeslot.get("course"),
                    "day_of_week": timeslot.get("day_of_week"),
                    "session_date": session_row.get("session_date"),
                    "start_time": timeslot.get("start_time"),
                    "end_time": timeslot.get("end_time"),
                    "campus": timeslot.get("campus"),
                    "classroom": timeslot.get("classroom"),
                    "teacher": teacher_map.get(timeslot.get("teacher"), timeslot.get("teacher")),
                    "attendance_status": attendance_by_session_student.get(
                        (session_row["name"], student_name)
                    ),
                    "is_makeup_booking": is_makeup_booking_row(attendance_row),
                }
            )

    sessions.sort(
        key=lambda row: (
            getdate(row.get("session_date")) if row.get("session_date") else getdate(today()),
            row.get("start_time") or "",
        )
    )
    return {"sessions": sessions}


def _filter_parent_visible_attendance_rows(attendance_rows):
    enrollment_names = sorted({
        row.get("source_document")
        for row in attendance_rows
        if row.get("source_doctype") == "Enrollment" and row.get("source_document")
    })
    active_enrollments = set()
    if enrollment_names:
        active_enrollments = set(frappe.get_all(
            "Enrollment",
            filters={"name": ["in", enrollment_names], "status": "Active"},
            or_filters=open_enrollment_or_filters(),
            pluck="name",
            limit_page_length=0,
        ))

    visible = []
    for row in attendance_rows:
        if row.get("status") in {"Cancelled", "Leave"}:
            continue
        if row.get("source_doctype") == "Enrollment" and row.get("source_document") not in active_enrollments:
            continue
        visible.append(row)
    return visible


def _active_enrollment_pairs(student_names, weekly_timeslots):
    weekly_timeslots = sorted({value for value in weekly_timeslots if value})
    if not student_names or not weekly_timeslots:
        return set()
    rows = frappe.get_all(
        "Enrollment",
        filters={
            "student": ["in", student_names],
            "weekly_timeslot": ["in", weekly_timeslots],
            "status": "Active",
        },
        or_filters=open_enrollment_or_filters(),
        fields=["student", "weekly_timeslot"],
        limit_page_length=0,
    )
    return {(row.get("student"), row.get("weekly_timeslot")) for row in rows}


def _is_full_term_attendance(row):
    return (row.get("enrollment_type") or "Full-Term") == "Full-Term"


def get_parent_vouchers_data(student=None):
    parent = _require_parent()
    students = _get_parent_students(parent.name)
    selected_student = _validate_student_filter(student, students)

    student_names = [selected_student] if selected_student else [row["name"] for row in students]
    if not student_names:
        return {"vouchers": []}

    voucher_fields = [
        "name",
        "student",
        "course",
        "original_session",
        "leave_request",
        "status",
        "issue_date",
        "expiry_date",
        "used_on_session",
        "used_date",
    ]
    if frappe.db.has_column("Makeup Voucher", "used_by_student"):
        voucher_fields.append("used_by_student")
    if frappe.db.has_column("Makeup Voucher", "voucher_label"):
        voucher_fields.append("voucher_label")

    vouchers = frappe.get_all(
        "Makeup Voucher",
        filters={"student": ["in", student_names]},
        fields=voucher_fields,
        order_by="issue_date desc, modified desc",
    )

    session_ids = {
        row.get("original_session") for row in vouchers if row.get("original_session")
    } | {row.get("used_on_session") for row in vouchers if row.get("used_on_session")}
    session_ids = {value for value in session_ids if value}

    session_rows = {}
    timeslot_map = {}
    teacher_map = {}
    if session_ids:
        session_list = frappe.get_all(
            "Course Sessions",
            filters={"name": ["in", list(session_ids)]},
            fields=["name", "weekly_timeslot", "session_date", "status", "start_time", "end_time"],
        )
        session_rows = {row["name"]: row for row in session_list}
        timeslot_map = _get_weekly_timeslot_map(
            [row["weekly_timeslot"] for row in session_list if row.get("weekly_timeslot")]
        )
        teacher_map = _get_teacher_name_map(
            [row["teacher"] for row in timeslot_map.values() if row.get("teacher")]
        )

    now_dt = now_datetime()
    payload = []
    for voucher in vouchers:
        original_session = session_rows.get(voucher.get("original_session"))
        original_timeslot = (
            timeslot_map.get(original_session.get("weekly_timeslot")) if original_session else None
        )

        original_timeslot = session_timeslot(original_session, original_timeslot)
        leave_start_dt = None
        if original_session and original_session.get("session_date") and original_timeslot and original_timeslot.get("start_time"):
            leave_start_dt = datetime.combine(
                getdate(original_session.get("session_date")),
                get_time(original_timeslot.get("start_time")),
            )

        can_cancel_leave = bool(
            voucher.get("status") == "Valid" and leave_start_dt and leave_start_dt > now_dt
        )
        cancel_reason = None
        if voucher.get("status") == "Valid" and not can_cancel_leave:
            cancel_reason = "Class already started"

        payload.append(
            {
                "voucher_id": voucher.get("name"),
                "voucher_label": get_makeup_voucher_label(voucher),
                "student": voucher.get("student"),
                "student_display": get_student_display_name(voucher.get("student")),
                "course": voucher.get("course"),
                "status": voucher.get("status"),
                "issue_date": voucher.get("issue_date"),
                "expiry_date": voucher.get("expiry_date"),
                "used_on_session": voucher.get("used_on_session"),
                "used_date": voucher.get("used_date"),
                "used_by_student": voucher.get("used_by_student"),
                "leave_session_date": original_session.get("session_date") if original_session else None,
                "leave_day_of_week": original_timeslot.get("day_of_week") if original_timeslot else None,
                "leave_start_time": original_timeslot.get("start_time") if original_timeslot else None,
                "can_cancel_leave": can_cancel_leave,
                "cancel_leave_disabled_reason": cancel_reason,
                "leave_request": voucher.get("leave_request"),
                "teacher": teacher_map.get(original_timeslot.get("teacher")) if original_timeslot else None,
            }
        )

    return {"vouchers": payload}


def get_parent_invoices_data():
    parent = _require_parent()
    customer = parent.get("customer")
    if not customer:
        return {"invoices": []}

    invoices = frappe.get_all(
        "Sales Invoice",
        filters={"customer": customer, "docstatus": 1, "qas_invoice_type": ["not in", ["Store Order", "Material Order"]], "source_doctype": ["!=", "Store Order"]},
        fields=[
            "name",
            "posting_date",
            "due_date",
            "grand_total",
            "outstanding_amount",
            "status",
        ],
        order_by="posting_date desc, modified desc",
    )

    from qas_custom.services.stripe_trial_payments import payment_url

    settings = get_invoice_settings()
    payload = []
    for invoice in invoices:
        doc = frappe.get_doc("Sales Invoice", invoice["name"])
        store_credit_applied = float(get_invoice_store_credit_applied(doc.name) or 0)
        payable_amount = float(get_invoice_payable_amount(doc) or 0)
        payment_status = "Paid" if payable_amount <= 0 else (doc.status or "Unpaid")
        adjustments = [
            build_parent_invoice_adjustment(row)
            for row in doc.get("taxes", [])
            if is_parent_invoice_adjustment(row)
        ]
        payload.append(
            {
                "invoice_id": doc.name,
                **invoice_gst_context(doc),
                "school_name": settings.get("school_name"),
                "legal_name": settings.get("legal_name"),
                "abn": settings.get("abn"),
                "online_payment_url": payment_url(doc),
                "posting_date": doc.posting_date,
                "due_date": doc.due_date,
                "grand_total": float(doc.grand_total or 0),
                "invoice_total": float(get_invoice_total_amount(doc) or 0),
                "outstanding_amount": float(doc.outstanding_amount or 0),
                "store_credit_applied": store_credit_applied,
                "payable_amount": payable_amount,
                "invoice_link": parent_portal_invoice_link(doc.name),
                "payment_link": parent_portal_invoice_link(doc.name),
                "payment_status": payment_status,
                "status": doc.status,
                "additional_description": str(doc.get("qas_additional_description") or "").strip(),
                "payment_plan": _invoice_payment_plan_payload(doc),
                **get_invoice_payment_context(doc),
                "items": [build_parent_invoice_item(item) for item in doc.items],
                "adjustments": adjustments,
            }
        )

    return {"invoices": payload}


def _invoice_payment_plan_payload(doc):
	from qas_custom.modules.billing.payment_plans import payment_plan_payload

	return payment_plan_payload(doc)
