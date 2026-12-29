from __future__ import annotations

import json
import re
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
from hashlib import sha256
from hmac import compare_digest

import frappe
from qas_custom.services.session_schedule import session_timeslot
from frappe import _
from frappe.utils import cint, flt, get_time, getdate, now_datetime, time_diff_in_seconds
from redis.exceptions import RedisError

from qas_custom.services.billing_enrollment import (
	convert_inquiry_to_full_term_core,
	mark_inquiry_inactive_core,
)
from qas_custom.modules.attendance.commands import (
	cancel_trial_inquiry_attendance_entries,
	ensure_trial_inquiry_attendance_entry,
	remove_trial_inquiry_attendance_entries,
)
from qas_custom.modules.inquiry import attribution as trial_attribution
from qas_custom.modules.notifications.commands import get_trial_class_reminder_summary, send_trial_class_reminder
from qas_custom.services.trial_invoice import enqueue_trial_invoice_for_inquiry, get_trial_invoice_status
from qas_custom.modules.trial_referrals import (
	is_referral_claim,
	prepare_referral_review,
	referral_requires_review,
	referral_summary,
)
from qas_custom.services import trial_forms
from qas_custom.services.class_attendance import get_student_session_attendance_entry
from qas_custom.utils.environment import sendmail_or_skip


TRIAL_FORM_ID = "5"
INQUIRY_TYPES = {"Trial Lesson", "School Visit"}
ADMIN_ROLES = {"System Manager", "School Admin"}
NEEDS_REVIEW_STATUS = "Needs Review"
AWAITING_PAYMENT_STATUS = "Awaiting Payment"
CUSTOMER_CONFIRMATION_VALUES = {"Pending", "Text Message Sent", "Customer Confirmed"}
CUSTOMER_CONFIRMATION_MUTABLE_STATUSES = {"Booked", "Rescheduled"}
DAY_ABBREVIATIONS = {
	"mon": "Monday",
	"monday": "Monday",
	"tue": "Tuesday",
	"tues": "Tuesday",
	"tuesday": "Tuesday",
	"wed": "Wednesday",
	"wednesday": "Wednesday",
	"thu": "Thursday",
	"thur": "Thursday",
	"thurs": "Thursday",
	"thursday": "Thursday",
	"fri": "Friday",
	"friday": "Friday",
	"sat": "Saturday",
	"saturday": "Saturday",
	"sun": "Sunday",
	"sunday": "Sunday",
}


def create_inquiry_data(payload=None, source="Manual"):
	_require_admin()
	payload = _get_payload(payload)
	return create_inquiry_core(payload, source=source, actor=frappe.session.user)


def create_inquiry_webhook_data(payload=None):
	payload = _get_payload(payload)
	_validate_webhook_token(payload)
	normalized = _normalize_webhook_payload(payload)
	values = None
	if normalized.get("inquiry_type") == "Trial Lesson":
		values = trial_attribution.extract_attribution(payload, normalized.get("external_submission_id"))
	return _create_trial_inquiry_once(normalized, trial_attribution.without_attribution(payload), values)


def create_trial_form_webhook_data(payload=None):
	submission_id = None
	try:
		payload = _get_payload(payload)
		_validate_trial_form_webhook_token()
		mapped = _map_trial_form_payload(payload)
		submission_id = mapped["submission_id"]
		normalized = _normalize_webhook_payload(mapped)
		if mapped["form_id"] != TRIAL_FORM_ID:
			# Kept out of mapped, which is stored as the readable raw payload.
			normalized["pay_first"] = trial_forms.pay_first_fields(payload)
		values = trial_attribution.extract_attribution(payload, submission_id)
		return _create_trial_inquiry_once(normalized, mapped, values)
	except Exception as exc:
		trial_attribution.log_submission_error("Trial form webhook failed", submission_id, type(exc).__name__)
		raise


def _map_trial_form_payload(payload):
	submission = payload.get("__submission") if isinstance(payload, dict) else None
	if not isinstance(submission, dict):
		frappe.throw(_("Trial form submission metadata is required."))
	form_id = submission.get("form_id")
	submission_id = submission.get("id")
	form_id = str(form_id)
	pay_first = form_id != TRIAL_FORM_ID and bool(trial_forms.pay_first_route(form_id))
	if (form_id != TRIAL_FORM_ID and not pay_first) or type(submission_id) not in (str, int) or not str(submission_id).strip():
		frappe.throw(_("Trial form ID and submission ID are required."))

	mapped = {
		key: payload.get(key)
		for key in (
			"formname", "class_session", "trialclassdate", "parent_name", "student_name",
			"student_dob", "email", "phone",
		)
	}
	for key in ("specialrequest", "description", "referedbysomeone", "input_text_1"):
		if key in payload:
			mapped[key] = payload[key]
	for key in ("serial_number", "created_at", "updated_at", "source_url"):
		mapped[key] = submission.get(key)

	special_needs = _normalize_scalar(payload.get("description")) or ""
	if len(special_needs) > 500:
		suffix = "… [truncated]"
		special_needs = special_needs[:500 - len(suffix)] + suffix

	mapped.update(
		form_id=form_id,
		submission_id=str(submission_id).strip(),
		submitted_at=submission.get("created_at"),
		inquiry_type="Trial Lesson",
		source="Fluent Form",
		referral_source=payload.get("input_radio"),
		referral_detail=payload.get("input_text_1"),
		special_needs=special_needs,
	)
	if pay_first:
		# These forms have no referral offer; a stray field must not hold the payment.
		mapped.pop("input_text_1", None)
		mapped.update(referral_detail=None)
	return mapped


@contextmanager
def _submission_lock(key):
	lock = None
	acquired = False
	try:
		with suppress(RedisError):
			digest = sha256(key.encode()).hexdigest()
			lock = frappe.cache.lock(
				f"qas-trial-intake:{frappe.local.site}:{digest}", timeout=60, blocking_timeout=10
			)
			acquired = lock.acquire()
		yield
	finally:
		if acquired:
			with suppress(RedisError):
				lock.release()


def _create_trial_inquiry_once(normalized, raw_payload, attribution):
	"""Own the webhook transaction and commit before letting another delivery proceed."""
	key = normalized.get("external_submission_id")
	if not key:
		frappe.throw(_("External submission ID is required."))

	normalized.update(skip_confirmation=True, require_bookable_session=True, raw_webhook_payload=raw_payload)
	from qas_custom.services.marketing_notifications import record_webhook_trial

	with _submission_lock(key):
		for attempt in range(2):
			# The request may have opened a read snapshot before waiting for the lock.
			frappe.db.rollback()
			existing = _get_existing_webhook_inquiry(key)
			if existing:
				return _duplicate_trial_webhook_response(existing, key, attribution)
			try:
				detail = create_inquiry_core(
					normalized, source=normalized.get("source") or "Webhook", actor=None,
					commit=False, attribution=attribution,
				)
				inquiry_id = (detail.get("inquiry") or {}).get("id")
				record_webhook_trial(inquiry_id)
			except (frappe.UniqueValidationError, frappe.DuplicateEntryError, frappe.QueryDeadlockError):
				frappe.db.rollback()
				frappe.clear_messages()
				existing = _get_existing_webhook_inquiry(key)
				if existing:
					return _duplicate_trial_webhook_response(existing, key, attribution)
				if attempt:
					raise
			except Exception:
				frappe.db.rollback()
				raise
			else:
				frappe.db.commit()
				break

	return _build_webhook_response(inquiry_id, status="created", duplicate=False)


def _duplicate_trial_webhook_response(inquiry, submission_id, attribution):
	if attribution:
		try:
			trial_attribution.enrich_if_missing(inquiry, attribution)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			trial_attribution.log_submission_error("Trial attribution enrichment failed", submission_id)
	return _build_webhook_response(inquiry, status="duplicate", duplicate=True)


def create_school_visit_webhook_data(payload=None):
	"""Create a School Visit Inquiry from the public Fluent Form.

	The adapter owns the external form contract while the shared Inquiry core
	continues to own family matching, appointment validation, notifications, and
	duplicate-safe creation.
	"""
	payload = _get_payload(payload)
	_validate_webhook_token(payload)
	normalized = _normalize_school_visit_webhook_payload(payload)
	external_submission_id = normalized.get("external_submission_id")
	if not external_submission_id:
		frappe.throw(_("External submission ID is required."))

	existing = _get_existing_webhook_inquiry(external_submission_id)
	if existing:
		return _build_webhook_response(existing, status="duplicate", duplicate=True)

	normalized["skip_confirmation"] = True
	normalized["raw_webhook_payload"] = payload
	detail = create_inquiry_core(normalized, source="Fluent Form", actor=None)
	inquiry_id = (detail.get("inquiry") or {}).get("id")
	return _build_webhook_response(inquiry_id, status="created", duplicate=False)


def get_inquiry_data(inquiry=None):
	_require_admin()
	if not inquiry:
		frappe.throw(_("Inquiry is required."))
	return build_inquiry_detail(inquiry)


def send_trial_class_reminder_core(inquiry=None):
	if not inquiry:
		frappe.throw(_("Inquiry is required."))
	inquiry_doc = frappe.get_doc("Inquiry", inquiry)
	send_trial_class_reminder(inquiry_doc)
	frappe.db.commit()
	return build_inquiry_detail(inquiry_doc.name)


def update_inquiry_confirmation_core(
	inquiry=None,
	confirmation_status=None,
	expected_course_session=None,
	expected_campus=None,
	expected_appointment_date=None,
	expected_appointment_time=None,
	actor=None,
):
	if not inquiry:
		frappe.throw(_("Inquiry is required."))
	confirmation_status = (confirmation_status or "").strip()
	if confirmation_status not in CUSTOMER_CONFIRMATION_VALUES:
		frappe.throw(_("Customer confirmation must be Pending, Text Message Sent, or Customer Confirmed."))

	inquiry_doc = frappe.get_doc("Inquiry", inquiry)
	if inquiry_doc.inquiry_type not in INQUIRY_TYPES:
		frappe.throw(_("Customer confirmation is available only for Trial Lesson or School Visit inquiries."))
	if inquiry_doc.status not in CUSTOMER_CONFIRMATION_MUTABLE_STATUSES:
		frappe.throw(_("Customer confirmation can be changed only for Booked or Rescheduled inquiries."))

	if inquiry_doc.inquiry_type == "Trial Lesson":
		current_course_session = (inquiry_doc.get("course_session") or "").strip()
		expected_course_session = (expected_course_session or "").strip()
		if current_course_session != expected_course_session:
			frappe.throw(_("The trial session changed after this Inquiry was opened. Refresh and try again."))
		if confirmation_status in {"Text Message Sent", "Customer Confirmed"} and not current_course_session:
			frappe.throw(_("A Course Session is required before customer contact can be recorded."))
	else:
		current_appointment = (
			_confirmation_appointment_value(inquiry_doc.get("campus")),
			_confirmation_appointment_value(inquiry_doc.get("current_appointment_date")),
			_confirmation_appointment_value(inquiry_doc.get("current_appointment_time")),
		)
		expected_appointment = (
			_confirmation_appointment_value(expected_campus),
			_confirmation_appointment_value(expected_appointment_date),
			_confirmation_appointment_value(expected_appointment_time),
		)
		if current_appointment != expected_appointment:
			frappe.throw(_("The School Visit appointment changed after this Inquiry was opened. Refresh and try again."))
		if not all(current_appointment):
			frappe.throw(_("Campus, appointment date, and appointment time are required before customer confirmation can be changed."))
	if confirmation_status == "Text Message Sent":
		if not (inquiry_doc.get("contact_phone") or "").strip():
			frappe.throw(_("A parent contact phone is required before recording a text message."))
		if not _get_campus_address(inquiry_doc.get("campus")):
			frappe.throw(_("The booked Campus must have an address before recording a text message."))

	previous_status = (inquiry_doc.get("confirmation_status") or "Not Required").strip()
	if confirmation_status == "Text Message Sent" and previous_status == "Customer Confirmed":
		return build_inquiry_detail(inquiry_doc.name)
	if previous_status == confirmation_status:
		return build_inquiry_detail(inquiry_doc.name)

	inquiry_doc.confirmation_status = confirmation_status
	inquiry_doc.save(ignore_permissions=True)
	inquiry_doc.add_comment(
		"Info",
		_("Customer confirmation changed from {0} to {1} by {2}.").format(
			previous_status,
			confirmation_status,
			actor or frappe.session.user,
		),
	)
	frappe.db.commit()
	return build_inquiry_detail(inquiry_doc.name)


def _confirmation_appointment_value(value):
	return str(value or "").strip()


def reschedule_inquiry_data(inquiry=None, payload=None):
	_require_admin()
	payload = _get_payload(payload)
	inquiry = inquiry or payload.get("inquiry")
	return reschedule_inquiry_core(inquiry, payload, actor=frappe.session.user)


def assign_inquiry_course_session_data(inquiry=None, course_session=None):
	_require_admin()
	payload = _get_payload()
	inquiry = inquiry or payload.get("inquiry")
	course_session = course_session or payload.get("course_session")
	return assign_inquiry_course_session_core(inquiry, course_session, status="Booked")


def mark_inquiry_completed_data(inquiry=None):
	_require_admin()
	return mark_inquiry_status_core(inquiry, "Completed", actor=frappe.session.user)


def mark_inquiry_no_show_data(inquiry=None):
	_require_admin()
	return mark_inquiry_status_core(inquiry, "No-show", actor=frappe.session.user)


def mark_inquiry_cancelled_data(inquiry=None):
	_require_admin()
	return mark_inquiry_status_core(inquiry, "Cancelled", actor=frappe.session.user)


def mark_inquiry_follow_up_data(inquiry=None):
	_require_admin()
	return mark_inquiry_status_core(inquiry, "Follow-up", actor=frappe.session.user)


def convert_inquiry_data(inquiry=None, course_session=None, payload=None):
	_require_admin()
	payload = _get_payload(payload)
	inquiry = inquiry or payload.get("inquiry")
	course_session = course_session or payload.get("course_session")
	return convert_inquiry_to_full_term_core(inquiry, course_session, actor=frappe.session.user)


def mark_inquiry_inactive_data(inquiry=None, inactive_reason=None, payload=None):
	_require_admin()
	payload = _get_payload(payload)
	inquiry = inquiry or payload.get("inquiry")
	inactive_reason = inactive_reason if inactive_reason is not None else payload.get("inactive_reason")
	return mark_inquiry_inactive_core(inquiry, inactive_reason, actor=frappe.session.user)


def add_inquiry_note_data(inquiry=None, note=None):
	_require_admin()
	payload = _get_payload()
	inquiry = inquiry or payload.get("inquiry")
	note = note if note is not None else payload.get("note")
	return add_inquiry_note_core(inquiry, note, actor=frappe.session.user)


def create_inquiry_core(payload: dict, source="Manual", actor=None, commit=True, *, attribution=None):
	payload = _normalize_inquiry_payload(payload)
	inquiry_type = payload.get("inquiry_type")
	if inquiry_type not in INQUIRY_TYPES:
		frappe.throw(_("Inquiry type must be Trial Lesson or School Visit."))

	parent = _resolve_parent(payload, inquiry_type)
	student = _resolve_student(payload, parent, inquiry_type)
	session_context = None
	appointment_context = None
	review_reason = None
	if inquiry_type == "Trial Lesson":
		session_context, review_reason = _resolve_trial_session_context(payload, inquiry_type)
	else:
		appointment_context, review_reason = _resolve_school_visit_context(payload)

	if inquiry_type == "Trial Lesson" and session_context and not student:
		frappe.throw(_("A linked student is required before booking a trial lesson into a course session."))
	if inquiry_type == "Trial Lesson" and session_context and payload.get("prevent_duplicate_student_session"):
		_assert_no_duplicate_trial_inquiry(student, session_context["session"].get("name"))

	current_date, current_time = _get_requested_trial_datetime(payload)
	pay_first = payload.get("pay_first") if inquiry_type == "Trial Lesson" else None
	requested_session = None
	if pay_first is not None:
		from qas_custom.services.trial_checkout import intake_block_reason

		if session_context:
			requested_session = session_context["session"].get("name")
			current_date = session_context["session"].get("session_date")
			current_time = session_context["timeslot"].get("start_time")
			payload["campus"] = session_context.get("campus")
			payload["preferred_course"] = session_context["timeslot"].get("course")
			session_context = None
		blocked = intake_block_reason(
			parent=parent, student=student, campus=payload.get("campus"),
			course=_resolve_course(payload.get("preferred_course") or payload.get("course")),
			date=current_date, time=current_time, course_session=requested_session,
		)
		# A wrong or missing class time never stops the payment; it is settled afterwards.
		review_reason = blocked
	is_referral = inquiry_type == "Trial Lesson" and is_referral_claim(payload)
	initial_status = _get_initial_inquiry_status(session_context or appointment_context, review_reason)
	inquiry_doc = frappe.new_doc("Inquiry")
	inquiry_doc.inquiry_type = inquiry_type
	inquiry_doc.source = source or payload.get("source") or "Manual"
	_set_if_field(inquiry_doc, "webhook_source", payload.get("webhook_source") or payload.get("source"))
	_set_if_field(inquiry_doc, "external_submission_id", payload.get("external_submission_id"))
	_set_if_field(inquiry_doc, "external_form_id", payload.get("form_id"))
	_set_if_field(inquiry_doc, "external_serial_number", payload.get("serial_number"))
	_set_if_field(inquiry_doc, "external_submitted_at", _parse_datetime_value(payload.get("submitted_at")))
	source_url = payload.get("source_url")
	_set_if_field(inquiry_doc, "source_url", source_url[:140] if source_url else None)
	_set_if_field(inquiry_doc, "raw_webhook_payload", _safe_json_dumps(payload.get("raw_webhook_payload")))
	inquiry_doc.status = NEEDS_REVIEW_STATUS if is_referral else initial_status
	inquiry_doc.campus = (
		session_context.get("campus")
		if session_context
		else appointment_context.get("campus")
		if appointment_context
		else payload.get("campus")
		if inquiry_type == "Trial Lesson"
		else None
	)
	if pay_first is not None:
		inquiry_doc.requested_course_session = requested_session
		inquiry_doc.update({key: pay_first.get(key) for key in ("pay_key_hash", "meta_fbp", "meta_fbc")})
		if not review_reason:
			inquiry_doc.status = AWAITING_PAYMENT_STATUS
			inquiry_doc.payment_pending = 1
	inquiry_doc.parent = parent
	inquiry_doc.student = student
	inquiry_doc.contact_name = payload.get("contact_name") or payload.get("parent_name")
	inquiry_doc.contact_phone = payload.get("contact_phone") or payload.get("phone")
	inquiry_doc.contact_email = payload.get("contact_email") or payload.get("email")
	inquiry_doc.preferred_course = (
		session_context["timeslot"].get("course")
		if session_context
		else _resolve_course(payload.get("preferred_course") or payload.get("course"))
	)
	inquiry_doc.course_session = (
		session_context["session"].get("name")
		if session_context
		else None
		if review_reason
		else payload.get("course_session")
	)
	inquiry_doc.submitted_form_name = payload.get("submitted_form_name")
	inquiry_doc.submitted_student_name = payload.get("submitted_student_name") or payload.get("student_name")
	inquiry_doc.submitted_student_dob = payload.get("submitted_student_dob") or payload.get("date_of_birth")
	inquiry_doc.submitted_class_session = payload.get("submitted_class_session")
	inquiry_doc.submitted_trial_date = payload.get("submitted_trial_date")
	_set_special_needs_on_inquiry(inquiry_doc, payload)
	# A referring-family name is the authoritative claim. Keep the source value
	# consistent for reporting instead of relying on a checkbox or marketing field.
	referral_source = payload.get("referral_source")
	if referral_source and referral_source.casefold() == "chatgbt":
		referral_source = "ChatGPT"
	inquiry_doc.referral_source = "Referral" if is_referral else referral_source
	inquiry_doc.referral_detail = payload.get("referral_detail")
	if session_context:
		_apply_session_to_inquiry(inquiry_doc, session_context)
	elif appointment_context:
		inquiry_doc.current_appointment_date = appointment_context.get("appointment_date")
		inquiry_doc.current_appointment_time = appointment_context.get("appointment_time")
		inquiry_doc.review_reason = review_reason
	elif review_reason:
		if current_date:
			inquiry_doc.current_appointment_date = current_date
			inquiry_doc.current_appointment_time = current_time
			inquiry_doc.review_reason = review_reason
		elif pay_first is not None:
			inquiry_doc.review_reason = review_reason
	elif pay_first is not None:
		inquiry_doc.current_appointment_date = current_date
		inquiry_doc.current_appointment_time = current_time
	if is_referral:
		prepare_referral_review(inquiry_doc, resume_status=initial_status)
	inquiry_doc.confirmation_status = (
		"Not Required"
		if payload.get("skip_confirmation")
		else "Pending"
		if session_context or (appointment_context and not review_reason)
		else "Not Required"
	)
	inquiry_doc.reminder_status = "Not Required"
	inquiry_doc.flags.ignore_permissions = True
	trial_attribution.apply_attribution(inquiry_doc, attribution)
	inquiry_doc.insert()
	_sync_student_special_needs(student, payload)
	enqueue_trial_invoice_for_inquiry(inquiry_doc)

	if inquiry_doc.review_reason:
		_send_needs_review_alert(inquiry_doc, inquiry_doc.review_reason)

	if commit:
		frappe.db.commit()
	return build_inquiry_detail(inquiry_doc.name)


def reschedule_inquiry_core(inquiry: str | None, payload: dict, actor=None):
	if not inquiry:
		frappe.throw(_("Inquiry is required."))

	payload = _normalize_inquiry_payload(payload)
	inquiry_doc = frappe.get_doc("Inquiry", inquiry)
	if inquiry_doc.inquiry_type == "Direct Enrollment":
		frappe.throw(_("Use the Direct Enrollment assignment action to choose the first class."))
	if inquiry_doc.status in {"Cancelled", "Completed", "Converted", "Inactive"}:
		frappe.throw(_("This inquiry cannot be rescheduled from its current status."))

	if inquiry_doc.inquiry_type == "Trial Lesson":
		course_session = payload.get("course_session")
		if not course_session:
			frappe.throw(_("Course session is required for a trial lesson."))
		return assign_inquiry_course_session_core(inquiry_doc.name, course_session, status="Booked")

	appointment_date, appointment_time = _parse_appointment_datetime(payload)
	if not appointment_date:
		frappe.throw(_("Appointment date is required for a school visit."))
	if payload.get("campus"):
		inquiry_doc.campus = payload.get("campus")
	inquiry_doc.current_appointment_date = appointment_date
	inquiry_doc.current_appointment_time = appointment_time
	inquiry_doc.status = "Booked"
	inquiry_doc.save(ignore_permissions=True)
	frappe.db.commit()
	return build_inquiry_detail(inquiry_doc.name)


def assign_inquiry_course_session_core(inquiry: str | None, course_session: str | None, status="Booked"):
	if not inquiry:
		frappe.throw(_("Inquiry is required."))
	if not course_session:
		frappe.throw(_("Course session is required."))

	inquiry_doc = frappe.get_doc("Inquiry", inquiry)
	if inquiry_doc.inquiry_type != "Trial Lesson":
		frappe.throw(_("Course session can only be assigned to a trial lesson inquiry."))
	if inquiry_doc.status in {"Cancelled", "Completed", "Converted", "Inactive"}:
		frappe.throw(_("This inquiry cannot be assigned from its current status."))
	inquiry_doc.course_session = course_session
	if referral_requires_review(inquiry_doc):
		prepare_referral_review(inquiry_doc, resume_status=status or "Booked")
		inquiry_doc.status = NEEDS_REVIEW_STATUS
	else:
		inquiry_doc.status = status or "Booked"
	inquiry_doc.save(ignore_permissions=True)
	enqueue_trial_invoice_for_inquiry(inquiry_doc)
	frappe.db.commit()
	return build_inquiry_detail(inquiry_doc.name)


def mark_inquiry_status_core(inquiry: str | None, status: str, actor=None):
	if not inquiry:
		frappe.throw(_("Inquiry is required."))
	if status not in {"Cancelled", "Completed", "No-show", "Follow-up", "Further Trial Booked"}:
		frappe.throw(_("Unsupported inquiry status."))

	inquiry_doc = frappe.get_doc("Inquiry", inquiry)
	if inquiry_doc.inquiry_type == "Direct Enrollment" and status != "Cancelled":
		frappe.throw(_("Direct Enrollment applications can only be assigned or cancelled."))
	if inquiry_doc.status in {"Converted", "Inactive"}:
		frappe.throw(_("This inquiry cannot be updated from its current status."))
	if status == "Cancelled" and inquiry_doc.status in {"Completed", "Converted", "Inactive"}:
		frappe.throw(_("A completed inquiry cannot be cancelled."))
	if inquiry_doc.status == AWAITING_PAYMENT_STATUS and status != "Cancelled":
		frappe.throw(_("Choose a class session before recording attendance for an unpaid booking."))
	if status == "Follow-up" and inquiry_doc.status != "Completed":
		frappe.throw(_("Follow-up can only be started after the trial lesson is completed."))
	if status == "Further Trial Booked":
		if inquiry_doc.inquiry_type != "Trial Lesson":
			frappe.throw(_("Only Trial Lesson inquiries can be marked as Further Trial Booked."))
		if inquiry_doc.status not in {"Completed", "Follow-up"}:
			frappe.throw(_("Further Trial Booked can only be set after the trial lesson is completed or under follow-up."))
	if status in {"Completed", "No-show"} and inquiry_doc.status == "Cancelled":
		frappe.throw(_("A cancelled inquiry cannot be marked as attended or no-show."))
	if status == "Cancelled":
		if trial_forms.awaiting_first_payment(inquiry_doc):
			from qas_custom.services.trial_checkout import close_unpaid_booking

			close_unpaid_booking(inquiry_doc, actor=actor)
		else:
			_cancel_linked_trial_invoice_for_cancelled_inquiry(inquiry_doc, actor=actor)
	inquiry_doc.status = status
	inquiry_doc.save(ignore_permissions=True)
	frappe.db.commit()
	return build_inquiry_detail(inquiry_doc.name)


def _cancel_linked_trial_invoice_for_cancelled_inquiry(inquiry_doc, actor=None, send_notifications=True):
	"""Keep a cancelled Trial Inquiry from retaining an active Trial Invoice.

	The standard invoice cancellation service remains the single owner of payment
	reversal and Store Credit creation. Campus access has already been checked by
	the public Campus Admin action before it reaches this shared lifecycle core.
	"""
	if inquiry_doc.get("inquiry_type") != "Trial Lesson":
		return None

	from qas_custom.services.school_admin import (
		cancel_school_admin_invoice_data,
		delete_school_admin_draft_invoice_data,
	)
	from qas_custom.services.trial_invoice import _find_inquiry_invoice

	invoice_name = inquiry_doc.get("trial_invoice") or _find_inquiry_invoice(inquiry_doc.name)
	if not invoice_name or not frappe.db.exists("Sales Invoice", invoice_name):
		return None

	invoice = frappe.get_doc("Sales Invoice", invoice_name)
	if cint(invoice.docstatus) == 2:
		return {"invoice": invoice_name, "action": "already_cancelled"}

	reason = _("Trial Inquiry {0} was cancelled.").format(inquiry_doc.name)
	if cint(invoice.docstatus) == 0:
		delete_school_admin_draft_invoice_data(invoice=invoice_name, allow_campus_admin=True)
		if inquiry_doc.get("trial_invoice") == invoice_name:
			inquiry_doc.trial_invoice = None
		_add_cancelled_trial_invoice_note(
			inquiry_doc,
			_("Draft Trial Invoice {0} was deleted automatically because this Trial Inquiry was cancelled.").format(
				invoice_name
			),
			actor=actor,
		)
		return {"invoice": invoice_name, "action": "draft_deleted"}

	result = cancel_school_admin_invoice_data(
		invoice=invoice_name,
		reason=reason,
		send_notifications=send_notifications,
		allow_campus_admin=True,
	)
	credit_amount = flt(result.get("cancellation_store_credit_amount"))
	note = _("Trial Invoice {0} was cancelled automatically because this Trial Inquiry was cancelled.").format(invoice_name)
	if credit_amount > 0:
		note = _("{0} Payment of {1} was converted to the family's Store Credit.").format(
			note,
			frappe.format_value(credit_amount, {"fieldtype": "Currency"}),
		)
	_add_cancelled_trial_invoice_note(inquiry_doc, note, actor=actor)
	return result


def _add_cancelled_trial_invoice_note(inquiry_doc, note, actor=None):
	note_doc = frappe.new_doc("Inquiry Note")
	note_doc.inquiry = inquiry_doc.name
	note_doc.student = inquiry_doc.student
	note_doc.note = note
	note_doc.author = actor or frappe.session.user
	note_doc.edited_at = now_datetime()
	if note_doc.meta.has_field("note_type"):
		note_doc.note_type = "System"
	note_doc.flags.ignore_permissions = True
	note_doc.insert()


def add_inquiry_note_core(inquiry: str | None, note: str | None, actor=None, commit=True):
	if not inquiry:
		frappe.throw(_("Inquiry is required."))
	note = (note or "").strip()
	if not note:
		frappe.throw(_("Note is required."))

	inquiry_doc = frappe.get_doc("Inquiry", inquiry)
	note_doc = frappe.new_doc("Inquiry Note")
	note_doc.inquiry = inquiry_doc.name
	note_doc.student = inquiry_doc.student
	note_doc.note = note
	note_doc.author = actor or frappe.session.user
	note_doc.edited_at = now_datetime()
	if note_doc.meta.has_field("note_type"):
		note_doc.note_type = "Manual"
	note_doc.flags.ignore_permissions = True
	note_doc.insert()
	if commit:
		frappe.db.commit()
	return build_inquiry_detail(inquiry_doc.name)


def _assert_no_duplicate_trial_inquiry(student: str | None, course_session: str | None):
	if not student or not course_session:
		return
	existing = frappe.db.get_value(
		"Inquiry",
		{
			"inquiry_type": "Trial Lesson",
			"student": student,
			"course_session": course_session,
			"status": ["not in", ["Cancelled", "Inactive"]],
		},
		"name",
	)
	if existing:
		frappe.throw(_("Trial Inquiry {0} already exists for this student and Course Session.").format(existing))


def build_inquiry_detail(inquiry: str):
	inquiry_doc = frappe.get_doc("Inquiry", inquiry)
	reminder = get_trial_class_reminder_summary(inquiry_doc.name)
	if inquiry_doc.reminder_status:
		if not reminder:
			reminder = {"status": inquiry_doc.reminder_status}
		elif reminder.get("status") == "Logged":
			reminder["status"] = inquiry_doc.reminder_status
	from qas_custom.services.inquiry_parking import parking_summary

	return {
		"parking": parking_summary(inquiry_doc),
		"inquiry": _build_inquiry_payload(inquiry_doc, include_campus_address=True),
		"notes": _get_note_payloads(inquiry_doc.name),
		"reminder": reminder,
	}


def build_inquiry_summary(inquiry_doc_or_name):
	inquiry_doc = (
		frappe.get_doc("Inquiry", inquiry_doc_or_name)
		if isinstance(inquiry_doc_or_name, str)
		else inquiry_doc_or_name
	)
	return _build_inquiry_payload(inquiry_doc)


def _build_webhook_response(inquiry: str, status: str, duplicate: bool):
	detail = build_inquiry_detail(inquiry)
	inquiry_payload = detail.get("inquiry") or {}
	review_reason = inquiry_payload.get("review_reason") or ""
	return {
		"status": status,
		"duplicate": duplicate,
		"inquiry": inquiry_payload.get("id"),
		"inquiry_status": inquiry_payload.get("status"),
		"course_session": inquiry_payload.get("course_session"),
		"review_required": inquiry_payload.get("status") == NEEDS_REVIEW_STATUS,
		"review_reason": review_reason,
		"trial_invoice": inquiry_payload.get("trial_invoice"),
		"trial_invoice_status": inquiry_payload.get("trial_invoice_status"),
		"trial_invoice_message": inquiry_payload.get("trial_invoice_message"),
	}


def _get_existing_webhook_inquiry(external_submission_id: str | None):
	if not external_submission_id:
		return None
	if not frappe.get_meta("Inquiry").has_field("external_submission_id"):
		return None
	return frappe.db.get_value("Inquiry", {"external_submission_id": external_submission_id}, "name")


def _require_admin():
	if frappe.session.user == "Guest":
		frappe.throw(_("Login required."), frappe.PermissionError)
	roles = set(frappe.get_roles(frappe.session.user))
	if not roles.intersection(ADMIN_ROLES):
		frappe.throw(_("Only School Admin or System Manager users can manage inquiries."), frappe.PermissionError)


def _normalize_inquiry_payload(payload: dict):
	payload = payload or {}
	normalized = dict(payload)
	submission = normalized.get("__submission")
	if isinstance(submission, dict):
		submission_aliases = {
			"id": "submission_id",
			"form_id": "form_id",
			"serial_number": "serial_number",
			"submission_time": "submitted_at",
			"created_at": "created_at",
			"updated_at": "updated_at",
			"source_url": "source_url",
		}
		for source, target in submission_aliases.items():
			if not normalized.get(target) and submission.get(source):
				normalized[target] = submission.get(source)

	aliases = {
		"type": "inquiry_type",
		"request_type": "inquiry_type",
		"name": "contact_name",
		"parent_full_name": "parent_name",
		"mobile": "contact_phone",
		"phone_number": "contact_phone",
		"email_address": "contact_email",
		"student_full_name": "student_name",
		"student_dob": "date_of_birth",
		"dob": "date_of_birth",
		"session": "course_session",
		"appointment_date_time": "appointment_datetime",
		"formname": "submitted_form_name",
		"class_session": "submitted_class_session",
		"trialclassdate": "submitted_trial_date",
		"input_radio": "referral_source",
		"Other": "referral_detail",
		"input_text_1": "referral_detail",
	}
	for source, target in aliases.items():
		if not normalized.get(target) and normalized.get(source):
			normalized[target] = normalized.get(source)
	_normalize_special_needs(normalized)

	normalized["parent_name"] = _normalize_name_value(normalized.get("parent_name"))
	normalized["student_name"] = _normalize_name_value(normalized.get("student_name"))
	normalized["contact_name"] = _normalize_name_value(normalized.get("contact_name"))
	normalized["submitted_student_name"] = _normalize_name_value(
		normalized.get("submitted_student_name") or normalized.get("student_name")
	)
	normalized["submitted_class_session"] = _normalize_scalar(normalized.get("submitted_class_session"))
	normalized["referral_source"] = _normalize_scalar(normalized.get("referral_source"))
	normalized["referral_detail"] = _normalize_scalar(normalized.get("referral_detail"))
	_normalize_appointment_aliases(normalized)
	if not normalized.get("contact_email") and normalized.get("email"):
		normalized["contact_email"] = normalized.get("email")
	if not normalized.get("contact_phone") and normalized.get("phone"):
		normalized["contact_phone"] = normalized.get("phone")
	if not normalized.get("email") and normalized.get("contact_email"):
		normalized["email"] = normalized.get("contact_email")
	if not normalized.get("phone") and normalized.get("contact_phone"):
		normalized["phone"] = normalized.get("contact_phone")
	if normalized.get("date_of_birth"):
		normalized["date_of_birth"] = _parse_date(normalized.get("date_of_birth"), "Student DOB")
	if normalized.get("submitted_student_dob"):
		normalized["submitted_student_dob"] = _parse_date(normalized.get("submitted_student_dob"), "Student DOB")
	elif normalized.get("date_of_birth"):
		normalized["submitted_student_dob"] = normalized.get("date_of_birth")
	if normalized.get("submitted_trial_date"):
		normalized["submitted_trial_date"] = _parse_date(normalized.get("submitted_trial_date"), "Trial date")
		if not normalized.get("appointment_date"):
			normalized["appointment_date"] = normalized.get("submitted_trial_date")
	if normalized.get("submitted_form_name") and not normalized.get("inquiry_type"):
		normalized["inquiry_type"] = _infer_inquiry_type(normalized)

	if normalized.get("inquiry_type"):
		normalized["inquiry_type"] = _normalize_inquiry_type(normalized.get("inquiry_type"))
	for fieldname in (
		"form_id",
		"submission_id",
		"serial_number",
		"submitted_at",
		"created_at",
		"updated_at",
		"source_url",
		"external_submission_id",
	):
		normalized[fieldname] = _normalize_scalar(normalized.get(fieldname))
	if not normalized.get("submitted_at"):
		normalized["submitted_at"] = normalized.get("created_at")
	if not normalized.get("external_submission_id"):
		form_id = normalized.get("form_id")
		submission_id = normalized.get("submission_id")
		if form_id and submission_id:
			normalized["external_submission_id"] = f"fluent_form:{form_id}:{submission_id}"
	return normalized


def _normalize_special_needs(normalized: dict):
	fieldnames = ("special_needs", "special_need", "teaching_notes")
	source_field = next((fieldname for fieldname in fieldnames if fieldname in normalized), None)
	normalized["_special_needs_provided"] = source_field is not None
	if source_field and source_field != "special_needs":
		normalized["special_needs"] = normalized.get(source_field)

	if source_field is None:
		return
	normalized["special_needs"] = _normalize_scalar(normalized.get("special_needs")) or ""
	if len(normalized["special_needs"]) > 500:
		frappe.throw(_("Special Needs must be 500 characters or fewer."))


def _set_special_needs_on_inquiry(inquiry_doc, payload: dict):
	if not payload.get("_special_needs_provided"):
		return
	if not frappe.db.has_column("Inquiry", "special_needs"):
		frappe.throw(_("Inquiry Special Needs is not available on this site. Please run migrate."))
	inquiry_doc.special_needs = payload.get("special_needs") or ""


def _sync_student_special_needs(student: str | None, payload: dict):
	if not student or not payload.get("_special_needs_provided"):
		return
	if not frappe.db.has_column("Student", "teaching_notes"):
		frappe.throw(_("Student Special Needs is not available on this site. Please run migrate."))
	student_doc = frappe.get_doc("Student", student)
	student_doc.teaching_notes = payload.get("special_needs") or ""
	student_doc.save(ignore_permissions=True)


def _normalize_webhook_payload(payload: dict):
	normalized = _normalize_inquiry_payload(payload)
	normalized["source"] = normalized.get("source") or (
		"Fluent Form" if normalized.get("form_id") or normalized.get("submission_id") else "Webhook"
	)
	normalized["webhook_source"] = normalized.get("webhook_source") or normalized.get("source")
	return normalized


def _normalize_school_visit_webhook_payload(payload: dict):
	"""Pin a public form delivery to the School Visit workflow.

	A form integration must never be able to accidentally attach a School Visit
	to a class session merely because an unrelated field is present in its body.
	"""
	normalized = _normalize_webhook_payload(payload)
	normalized["inquiry_type"] = "School Visit"
	normalized["source"] = "Fluent Form"
	normalized["webhook_source"] = normalized.get("webhook_source") or "Fluent Form"
	normalized["create_parent"] = True
	normalized["course_session"] = None
	normalized["submitted_class_session"] = None
	return normalized


def _normalize_appointment_aliases(normalized: dict):
	aliases = {
		"visit_date": "appointment_date",
		"tour_date": "appointment_date",
		"school_visit_date": "appointment_date",
		"selected_date": "appointment_date",
		"booking_date": "appointment_date",
		"visit_time": "appointment_time",
		"tour_time": "appointment_time",
		"school_visit_time": "appointment_time",
		"selected_time": "appointment_time",
		"booking_time": "appointment_time",
		"visit_datetime": "appointment_datetime",
		"tour_datetime": "appointment_datetime",
		"selected_datetime": "appointment_datetime",
		"child_name": "student_name",
		"child_dob": "date_of_birth",
		"message": "referral_detail",
		"customer_message": "referral_detail",
		"interested_course": "preferred_course",
		"requested_course": "preferred_course",
		"campus_to_visit": "campus",
		"campus_to_visit_": "campus",
		"date_for_the_visit": "appointment_date",
		"time_to_arrive": "appointment_time",
		"class_that_interest_you": "preferred_course",
		"class_that_interests_you": "preferred_course",
		"Campus to visit": "campus",
		"Date for the visit": "appointment_date",
		"Time to arrive": "appointment_time",
		"Class that interest you": "preferred_course",
		"Class that interests you": "preferred_course",
	}
	for source, target in aliases.items():
		if not normalized.get(target) and normalized.get(source):
			normalized[target] = normalized.get(source)


def _infer_inquiry_type(payload: dict):
	type_hint = " ".join(
		str(value or "")
		for value in (
			payload.get("submitted_form_name"),
			payload.get("inquiry_type"),
			payload.get("request_type"),
			payload.get("type"),
		)
	).lower()
	if any(keyword in type_hint for keyword in ("school visit", "school tour", "campus visit", "tour", "visit")):
		return "School Visit"
	if payload.get("appointment_date") and payload.get("appointment_time") and not payload.get("submitted_class_session"):
		return "School Visit"
	return "Trial Lesson"


def _normalize_inquiry_type(value):
	value = (value or "").strip().lower().replace("_", " ").replace("-", " ")
	if value in {"trial", "trial lesson", "trial class"}:
		return "Trial Lesson"
	if value in {"visit", "school visit", "campus visit", "tour", "school tour", "open day"}:
		return "School Visit"
	return value.title()


def _validate_trial_form_webhook_token():
	expected = frappe.conf.get("qas_trial_form_webhook_secret")
	if not expected:
		frappe.throw(_("Trial form webhook secret is not configured."), frappe.PermissionError)
	request = getattr(frappe.local, "request", None)
	token = request.headers.get("X-QAS-Webhook-Secret") if request else None
	if not _webhook_tokens_match(token, expected):
		frappe.throw(_("Invalid trial form webhook token."), frappe.PermissionError)


def _validate_webhook_token(payload: dict):
	expected = frappe.conf.get("qas_inquiry_webhook_secret") or frappe.conf.get("inquiry_webhook_secret")
	previous = frappe.conf.get("qas_inquiry_webhook_secret_previous")
	if not expected and not previous:
		frappe.throw(_("Inquiry webhook secret is not configured."), frappe.PermissionError)

	request = getattr(frappe.local, "request", None)
	headers = request.headers if request else {}
	header_token = (
		headers.get("X-QAS-Webhook-Secret")
		or headers.get("X-QAS-Webhook-Token")
		or headers.get("X-Inquiry-Webhook-Token")
	)
	token = header_token or payload.get("webhook_token") or payload.get("token")
	if _webhook_tokens_match(token, expected):
		return
	if _webhook_tokens_match(token, previous):
		_log_previous_webhook_token_use()
		return
	frappe.throw(_("Invalid inquiry webhook token."), frappe.PermissionError)


def _webhook_tokens_match(token, expected):
	return bool(token and expected and compare_digest(str(token).encode(), str(expected).encode()))


def _log_previous_webhook_token_use():
	request = getattr(frappe.local, "request", None)
	path = request.path.rsplit("/", 1)[-1] if request else ""
	command = (frappe.form_dict or {}).get("cmd") or path
	entrypoint = str(command).rsplit(".", 1)[-1]
	if entrypoint not in {
		"inquiry_webhook_create", "school_visit_webhook_create",
		"enrollment_webhook_create", "website_registration_create",
	}:
		entrypoint = "unknown"
	timestamp = now_datetime()
	with suppress(Exception):
		key = frappe.cache.make_key(f"qas-inquiry-previous-secret:{entrypoint}:{timestamp.date()}")
		if frappe.cache.set(key, "1", nx=True, ex=86400):
			frappe.log_error(
				title="Previous inquiry webhook secret used",
				message=f"{entrypoint} at {timestamp.isoformat()}",
				defer_insert=True,
			)


def _resolve_parent(payload: dict, inquiry_type: str | None = None):
	parent = payload.get("parent")
	if parent:
		_validate_exists("Parent", parent, _("Parent was not found."))
		_update_parent_contact_if_blank(
			parent,
			payload.get("parent_name") or payload.get("contact_name"),
			payload.get("contact_phone") or payload.get("phone"),
		)
		return parent

	parent_name = payload.get("parent_name") or payload.get("contact_name")
	phone = payload.get("contact_phone") or payload.get("phone")
	linked_user = payload.get("linked_user")
	email = (payload.get("contact_email") or payload.get("email") or "").strip().lower()
	if inquiry_type == "Trial Lesson" and payload.get("submitted_form_name") and not email:
		frappe.throw(_("Parent email is required for trial form submissions."))
	if linked_user:
		parent = frappe.db.get_value("Parent", {"linked_user": linked_user}, "name")
		if parent:
			_update_parent_contact_if_blank(parent, parent_name, phone)
			return parent

	if inquiry_type == "School Visit" and not payload.get("create_parent"):
		if email:
			user = frappe.db.exists("User", email) or frappe.db.get_value("User", {"email": email}, "name")
			if user:
				parent = frappe.db.get_value("Parent", {"linked_user": user}, "name")
				if parent:
					_update_parent_contact_if_blank(parent, parent_name, phone)
					return parent
		return None

	user = _get_or_create_user_for_parent(email, parent_name) if email else None
	if user:
		parent = frappe.db.get_value("Parent", {"linked_user": user}, "name")
		if parent:
			_update_parent_contact_if_blank(parent, parent_name, phone)
			return parent

		parent_doc = frappe.new_doc("Parent")
		parent_doc.parent_name = parent_name or email
		parent_doc.linked_user = user
		parent_doc.mobile_number = _normalize_parent_phone(phone)
		parent_doc.flags.ignore_permissions = True
		parent_doc.insert()
		return parent_doc.name

	if payload.get("create_parent") and parent_name and linked_user:
		parent_doc = frappe.new_doc("Parent")
		parent_doc.parent_name = parent_name
		parent_doc.linked_user = linked_user
		parent_doc.mobile_number = _normalize_parent_phone(phone)
		parent_doc.flags.ignore_permissions = True
		parent_doc.insert()
		return parent_doc.name

	return None


def _resolve_student(payload: dict, parent: str | None, inquiry_type: str | None = None):
	student = payload.get("student")
	if student:
		_validate_exists("Student", student, _("Student was not found."))
		return student

	student_name = payload.get("student_name") or payload.get("submitted_student_name")
	date_of_birth = payload.get("date_of_birth") or payload.get("submitted_student_dob")
	if inquiry_type == "School Visit" and not (student_name and date_of_birth):
		return None
	student_name = student_name or "Student"
	if parent and date_of_birth:
		normalized_student_name = _normalize_student_identity_name(student_name)
		students = frappe.get_all(
			"Student",
			filters={"guardian": parent, "date_of_birth": date_of_birth},
			fields=["name", "student_name"],
			limit_page_length=0,
		)
		for candidate in students:
			if _normalize_student_identity_name(candidate.get("student_name")) == normalized_student_name:
				return candidate.get("name")

	if parent and student_name:
		student_doc = frappe.new_doc("Student")
		student_doc.student_name = student_name
		student_doc.guardian = parent
		student_doc.status = payload.get("student_status") or "Inactive"
		if date_of_birth:
			student_doc.date_of_birth = date_of_birth
		else:
			student_doc.name = _make_no_dob_student_docname(student_name)
			student_doc.flags.name_set = True
		student_doc.flags.ignore_permissions = True
		student_doc.insert()
		return student_doc.name

	return None


def _normalize_student_identity_name(value):
	return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _get_or_create_user_for_parent(email: str | None, parent_name: str | None):
	if not email:
		return None

	user = frappe.db.exists("User", email) or frappe.db.get_value("User", {"email": email}, "name")
	if user:
		return user

	user_doc = frappe.new_doc("User")
	user_doc.email = email
	user_doc.first_name = parent_name or email
	user_doc.enabled = 1
	user_doc.user_type = "Website User"
	user_doc.send_welcome_email = 0
	if frappe.db.exists("Role", "Parent"):
		user_doc.append("roles", {"role": "Parent"})
	user_doc.flags.ignore_permissions = True
	try:
		user_doc.insert()
	except frappe.DuplicateEntryError as exc:
		duplicate_doctype = exc.args[0] if len(exc.args) > 0 else None
		duplicate_name = str(exc.args[1] or "").strip().lower() if len(exc.args) > 1 else None
		if duplicate_doctype != "User" or duplicate_name != email:
			raise
		user = frappe.db.exists("User", email) or frappe.db.get_value("User", {"email": email}, "name")
		if user:
			return user
		raise
	return user_doc.name


def _update_parent_contact_if_blank(parent: str, parent_name: str | None, phone: str | None):
	updates = {}
	current = frappe.db.get_value("Parent", parent, ["parent_name", "mobile_number"], as_dict=True)
	if not current:
		return
	if parent_name and not current.get("parent_name"):
		updates["parent_name"] = parent_name
	parent_phone = _normalize_parent_phone(phone)
	if parent_phone and not current.get("mobile_number"):
		updates["mobile_number"] = parent_phone
	if updates:
		frappe.db.set_value("Parent", parent, updates, update_modified=False)


def _normalize_parent_phone(phone: str | None):
	phone = (phone or "").strip()
	if not phone:
		return None
	if phone.startswith("+"):
		return phone
	digits = re.sub(r"\D", "", phone)
	if len(digits) == 10 and digits.startswith("0"):
		return "+61" + digits[1:]
	return phone


def _make_no_dob_student_docname(student_name: str):
	base = (student_name or "Student").strip()
	for _ in range(5):
		name = f"{base}-no-dob-{frappe.generate_hash(length=8)}"
		if not frappe.db.exists("Student", name):
			return name
	return f"{base}-no-dob-{frappe.generate_hash(length=12)}"


def _resolve_trial_session_context(payload: dict, inquiry_type: str):
	if inquiry_type != "Trial Lesson":
		return None, None
	if payload.get("course_session"):
		try:
			return _get_session_context(
				payload.get("course_session"),
				require_bookable=bool(payload.get("require_bookable_session")),
			), None
		except Exception as exc:
			if payload.get("require_bookable_session") or payload.get("submitted_form_name"):
				return None, _("Submitted Course Session cannot be booked: {0}").format(str(exc))
			raise
	if not (payload.get("submitted_form_name") or payload.get("submitted_class_session")):
		return None, None

	mapping = _map_trial_form_session(payload)
	if mapping.get("campus") and not payload.get("campus"):
		payload["campus"] = mapping.get("campus")
	if mapping.get("course") and not payload.get("preferred_course"):
		payload["course"] = mapping.get("course")
	if mapping.get("appointment_date") and not payload.get("appointment_date"):
		payload["appointment_date"] = mapping.get("appointment_date")
	if mapping.get("appointment_time") and not payload.get("appointment_time"):
		payload["appointment_time"] = mapping.get("appointment_time")
	if mapping.get("course_session"):
		try:
			return _get_session_context(
				mapping.get("course_session"),
				require_bookable=bool(payload.get("require_bookable_session")),
			), None
		except Exception as exc:
			return None, _("Matched Course Session cannot be booked: {0}").format(str(exc))
	return None, mapping.get("reason") or _("Course Session could not be matched from the submitted trial form.")


def _resolve_school_visit_context(payload: dict):
	review_reasons = []
	if not (payload.get("contact_name") or payload.get("parent_name")):
		review_reasons.append(_("Contact name is required for a school tour."))
	if not (payload.get("contact_email") or payload.get("email")):
		review_reasons.append(_("Email is required for a school tour."))
	if not (payload.get("contact_phone") or payload.get("phone") or payload.get("contact_email") or payload.get("email")):
		review_reasons.append(_("Phone or email is required for a school tour."))

	campus = _resolve_campus(payload.get("campus"))
	if not campus:
		if payload.get("campus"):
			review_reasons.append(_("Campus could not be matched from the submitted school tour form."))
		else:
			review_reasons.append(_("Campus is required for a school tour."))

	appointment_date, appointment_time, datetime_reason = _parse_school_visit_appointment(payload)
	if datetime_reason:
		review_reasons.append(datetime_reason)

	context = {}
	if campus:
		context["campus"] = campus
	if appointment_date:
		context["appointment_date"] = appointment_date
	if appointment_time:
		context["appointment_time"] = appointment_time
	if appointment_date and appointment_time:
		context["appointment_start"] = datetime.combine(getdate(appointment_date), get_time(appointment_time))
		context["appointment_end"] = context["appointment_start"] + timedelta(minutes=15)

	return context or None, "; ".join(str(reason) for reason in review_reasons if reason) or None


def _map_trial_form_session(payload: dict):
	form_name = payload.get("submitted_form_name")
	class_session = payload.get("submitted_class_session")
	trial_date = payload.get("submitted_trial_date") or payload.get("appointment_date")
	derived_campus, derived_course_candidate = _derive_campus_and_course(form_name)
	campus = _resolve_campus(payload.get("campus")) or derived_campus
	course_candidate = (
		payload.get("preferred_course")
		or payload.get("course")
		or payload.get("class_type")
		or derived_course_candidate
	)
	# Keep the requested course even when the submission cannot be scheduled.
	course = _resolve_course(course_candidate)
	parsed_session = _parse_class_session(class_session)
	class_language = _parse_class_language(class_session)

	result = {
		"course": course,
		"campus": campus,
		"appointment_date": trial_date,
		"appointment_time": parsed_session.get("start_time") if parsed_session else None,
	}
	if not campus:
		result["reason"] = _("Campus could not be derived from submitted form name.")
		return result
	if not parsed_session:
		result["reason"] = _("Class session time could not be parsed from submitted form.")
		return result
	if not trial_date:
		result["reason"] = _("Trial date was not submitted.")
		return result

	if not course:
		result["reason"] = _("Course could not be uniquely matched from the submitted trial form.")
		return result

	if getdate(trial_date).strftime("%A") != parsed_session["day_of_week"]:
		result["reason"] = _("Submitted trial date weekday does not match class session weekday.")
		return result

	timeslot_filters = {
		"campus": campus,
		"day_of_week": parsed_session["day_of_week"],
		"start_time": parsed_session["start_time"],
		"course": course,
		"class_language": class_language,
	}
	if parsed_session.get("end_time"):
		timeslot_filters["end_time"] = parsed_session.get("end_time")
	if frappe.get_meta("Weekly Timeslot").has_field("status"):
		timeslot_filters["status"] = "Active"
	timeslots = frappe.get_all(
		"Weekly Timeslot",
		filters=timeslot_filters,
		fields=["name", "course", "class_language", "campus", "start_time", "end_time", "status"],
		order_by="modified desc",
		limit_page_length=0,
	)
	if not timeslots:
		result["reason"] = _("No Weekly Timeslot matched the submitted campus, weekday, and time.")
		return result

	timeslots_by_name = {row.name: row for row in timeslots}
	sessions = frappe.get_all(
		"Course Sessions",
		filters={"weekly_timeslot": ["in", list(timeslots_by_name)], "session_date": trial_date},
		fields=["name", "weekly_timeslot", "session_date", "status", "start_time", "end_time"],
		order_by="modified desc",
		limit_page_length=0,
	)
	if not sessions:
		result["reason"] = _("No Course Session matched the submitted trial date and schedule.")
		return result

	bookable_sessions = []
	cancelled_sessions = []
	started_sessions = []
	for session in sessions:
		timeslot = timeslots_by_name.get(session.get("weekly_timeslot"))
		if not timeslot:
			continue
		if session.get("status") == "Cancelled":
			cancelled_sessions.append(session)
		elif _course_session_has_started(session, timeslot):
			started_sessions.append(session)
		else:
			bookable_sessions.append(session)

	if len(bookable_sessions) > 1:
		result["reason"] = _("Multiple Course Sessions matched the submitted trial request.")
		return result
	if not bookable_sessions and len(cancelled_sessions) == len(sessions):
		result["reason"] = _("Matched Course Session is cancelled.")
		return result
	if not bookable_sessions and len(started_sessions) == len(sessions):
		result["reason"] = _("Matched Course Session has already started.")
		return result
	if not bookable_sessions:
		result["reason"] = _("No bookable Course Session matched the submitted trial date and schedule.")
		return result

	selected_session = bookable_sessions[0]
	result["course"] = timeslots_by_name[selected_session.weekly_timeslot].course
	result["course_session"] = selected_session.name
	return result


def _derive_campus_and_course(form_name: str | None):
	form_name = (form_name or "").strip()
	if not form_name:
		return None, None

	campuses = frappe.get_all("Campus", fields=["name"])
	matches = [
		row.name for row in campuses if _normalize_compare(row.name) and _normalize_compare(row.name) in _normalize_compare(form_name)
	]
	campus = sorted(matches, key=len, reverse=True)[0] if matches else None
	course_candidate = form_name
	if campus:
		course_candidate = re.sub(re.escape(campus), "", course_candidate, flags=re.IGNORECASE).strip(" -")
	return campus, course_candidate or None


def _resolve_course(course_candidate: str | None):
	candidate = (course_candidate or "").strip()
	if not candidate:
		return None
	if frappe.db.exists("Course", candidate):
		return candidate
	courses = frappe.get_all("Course", fields=["name"])
	normalized_candidate = _normalize_compare(candidate)
	matches = [
		row.name
		for row in courses
		if normalized_candidate
		and (
			_normalize_compare(row.name) == normalized_candidate
			or normalized_candidate in _normalize_compare(row.name)
			or _normalize_compare(row.name) in normalized_candidate
		)
	]
	return matches[0] if len(matches) == 1 else None


def _resolve_campus(campus_candidate: str | None):
	candidate = (campus_candidate or "").strip()
	if not candidate:
		return None
	if frappe.db.exists("Campus", candidate):
		return candidate
	campuses = frappe.get_all("Campus", fields=["name"])
	normalized_candidate = _normalize_compare(candidate)
	matches = [
		row.name
		for row in campuses
		if normalized_candidate
		and (
			_normalize_compare(row.name) == normalized_candidate
			or normalized_candidate in _normalize_compare(row.name)
			or _normalize_compare(row.name) in normalized_candidate
		)
	]
	return matches[0] if len(matches) == 1 else None


def _parse_class_session(class_session: str | None):
	value = (class_session or "").strip()
	match = re.search(r"([A-Za-z]+)\s+(\d{1,2}:\d{2})(?:\s*[-–]\s*(\d{1,2}:\d{2}))?", value)
	if not match:
		return None

	day = DAY_ABBREVIATIONS.get(match.group(1).lower())
	if not day:
		return None
	return {
		"day_of_week": day,
		"start_time": _normalize_time_string(match.group(2)),
		"end_time": _normalize_time_string(match.group(3)) if match.group(3) else None,
	}


def _parse_class_language(class_session: str | None):
	return "Chinese" if re.search(r"\(\s*in\s+chinese\s*\)", class_session or "", re.IGNORECASE) else "English"


def _normalize_name_value(value):
	if isinstance(value, dict):
		parts = [
			value.get("first_name"),
			value.get("middle_name"),
			value.get("last_name"),
		]
		return " ".join(str(part).strip() for part in parts if part).strip()
	return _normalize_scalar(value)


def _normalize_scalar(value):
	if isinstance(value, list):
		return ", ".join(str(item).strip() for item in value if str(item).strip())
	if isinstance(value, dict):
		return " ".join(str(item).strip() for item in value.values() if str(item).strip())
	if value is None:
		return None
	value = str(value).strip()
	return value or None


def _parse_date(value, label):
	if not value:
		return None
	if hasattr(value, "year") and hasattr(value, "month") and hasattr(value, "day"):
		return getdate(value)
	for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%m-%d-%Y", "%d-%m-%Y"):
		try:
			return datetime.strptime(str(value).strip(), fmt).date()
		except ValueError:
			pass
	try:
		return getdate(value)
	except Exception:
		frappe.throw(_("{0} is invalid.").format(label))


def _try_parse_date(value):
	if not value:
		return None
	try:
		return _parse_date(value, "Date")
	except Exception:
		return None


def _try_parse_time(value):
	if not value:
		return None
	try:
		return _normalize_time_string(value)
	except Exception:
		return None


def _parse_school_visit_appointment(payload: dict):
	appointment_date = _try_parse_date(payload.get("appointment_date"))
	appointment_time = _try_parse_time(payload.get("appointment_time"))
	appointment_datetime = payload.get("appointment_datetime")

	if appointment_datetime and (not appointment_date or not appointment_time):
		try:
			value = datetime.fromisoformat(str(appointment_datetime).strip().replace("Z", "+00:00"))
			appointment_date = appointment_date or value.date()
			appointment_time = appointment_time or value.time().replace(tzinfo=None).strftime("%H:%M:%S")
		except ValueError:
			return appointment_date, appointment_time, _("School tour appointment datetime is invalid.")

	missing = []
	if payload.get("appointment_date") and not appointment_date:
		missing.append(_("appointment date is invalid"))
	elif not appointment_date:
		missing.append(_("appointment date is required"))
	if payload.get("appointment_time") and not appointment_time:
		missing.append(_("appointment time is invalid"))
	elif not appointment_time:
		missing.append(_("appointment time is required"))

	return appointment_date, appointment_time, "; ".join(str(item) for item in missing if item) or None


def _normalize_time_string(value):
	if not value:
		return None
	return get_time(str(value)).strftime("%H:%M:%S")


def _normalize_compare(value):
	return re.sub(r"[^a-z0-9]+", "", (value or "").lower())


def _get_initial_inquiry_status(appointment_data, review_reason: str | None):
	if review_reason:
		return NEEDS_REVIEW_STATUS
	if appointment_data:
		return "Booked"
	return "New"


def sync_inquiry_course_session(inquiry_doc):
	if inquiry_doc.inquiry_type != "Trial Lesson":
		return

	old_doc = None if inquiry_doc.is_new() else inquiry_doc.get_doc_before_save()
	old_course_session = old_doc.course_session if old_doc else None

	if inquiry_doc.status == "Cancelled":
		if not inquiry_doc.is_new():
			cancel_trial_inquiry_attendance_entries(inquiry_doc.name)
		return

	# Parking and restoring a status must not reschedule the unchanged trial.
	if (inquiry_doc.status == "Parked" or (old_doc and old_doc.status == "Parked")) and old_course_session == inquiry_doc.course_session:
		return

	if old_course_session and old_course_session != inquiry_doc.course_session:
		remove_trial_inquiry_attendance_entries(inquiry_doc.name)

	if not inquiry_doc.course_session:
		return
	if not inquiry_doc.student:
		frappe.throw(_("Student is required before assigning a trial lesson course session."))

	session_context = _get_session_context(inquiry_doc.course_session)
	_apply_session_to_inquiry(inquiry_doc, session_context)
	if inquiry_doc.is_new():
		existing = get_student_session_attendance_entry(inquiry_doc.student, inquiry_doc.course_session)
		if existing and not (existing.get("status") == "Cancelled" and existing.get("enrollment_type") == "Trial"):
			# Keep intake reviewable without booking or changing the existing attendance.
			reason = _("This student is already listed for Course Session {0} (attendance {1}). Review this request before assigning another session or cancelling it.").format(
				inquiry_doc.course_session, existing.get("name")
			)
			inquiry_doc.review_reason = " ".join(filter(None, [inquiry_doc.get("review_reason"), reason]))
			inquiry_doc.course_session = None
			inquiry_doc.status = NEEDS_REVIEW_STATUS
			inquiry_doc.confirmation_status = "Not Required"
			return
	if referral_requires_review(inquiry_doc):
		inquiry_doc.status = NEEDS_REVIEW_STATUS
		return
	inquiry_doc.review_reason = None
	if not inquiry_doc.status or inquiry_doc.status in {"New", NEEDS_REVIEW_STATUS, "Follow-up"}:
		inquiry_doc.status = "Booked"
	if _should_reset_inquiry_confirmation(inquiry_doc, old_course_session):
		inquiry_doc.confirmation_status = "Pending"
	if not inquiry_doc.is_new():
		ensure_inquiry_attendance_entry(inquiry_doc)


def ensure_inquiry_attendance_entry(inquiry_doc):
	return ensure_trial_inquiry_attendance_entry(inquiry_doc)


def _should_reset_inquiry_confirmation(inquiry_doc, old_course_session):
	return (
		old_course_session != inquiry_doc.course_session
		or not inquiry_doc.confirmation_status
		or inquiry_doc.confirmation_status == "Not Required"
	)


def _apply_session_to_inquiry(inquiry_doc, session_context):
	inquiry_doc.course_session = session_context["session"].get("name")
	inquiry_doc.campus = session_context.get("campus")
	inquiry_doc.preferred_course = session_context["timeslot"].get("course")
	inquiry_doc.current_appointment_date = session_context["session"].get("session_date")
	inquiry_doc.current_appointment_time = session_context["timeslot"].get("start_time")


def _get_requested_trial_datetime(payload: dict):
	appointment_time = payload.get("appointment_time")
	if not appointment_time and payload.get("submitted_class_session"):
		parsed = _parse_class_session(payload.get("submitted_class_session"))
		appointment_time = parsed.get("start_time") if parsed else None
	return payload.get("appointment_date") or payload.get("submitted_trial_date"), appointment_time


def _parse_appointment_datetime(payload: dict):
	appointment_date = payload.get("appointment_date")
	appointment_time = payload.get("appointment_time")
	appointment_datetime = payload.get("appointment_datetime")
	if appointment_datetime and not appointment_date:
		try:
			value = datetime.fromisoformat(str(appointment_datetime).replace("Z", "+00:00"))
			appointment_date = value.date()
			appointment_time = value.time().replace(tzinfo=None)
		except ValueError:
			frappe.throw(_("Appointment datetime is invalid."))
	return appointment_date, appointment_time


def _get_session_context(course_session: str | None, require_bookable=False):
	if not course_session:
		frappe.throw(_("Course session is required."))
	session = frappe.db.get_value(
		"Course Sessions",
		course_session,
		["name", "weekly_timeslot", "session_date", "status", "start_time", "end_time"],
		as_dict=True,
	)
	if not session:
		frappe.throw(_("Course session was not found."))
	if not session.get("weekly_timeslot"):
		frappe.throw(_("Course session is missing a weekly timeslot."))

	timeslot = frappe.db.get_value(
		"Weekly Timeslot",
		session.get("weekly_timeslot"),
		["name", "course", "class_language", "campus", "classroom", "teacher", "start_time", "end_time"],
		as_dict=True,
	)
	timeslot = session_timeslot(session, timeslot)
	if not timeslot:
		frappe.throw(_("Weekly timeslot was not found."))
	if require_bookable:
		_validate_bookable_session(session, timeslot)
	else:
		_get_session_start(session, timeslot)
	return {"session": session, "timeslot": timeslot, "campus": timeslot.get("campus")}


def _get_session_start(session, timeslot):
	timeslot = session_timeslot(session, timeslot)
	if not session.get("session_date") or not timeslot.get("start_time"):
		frappe.throw(_("Course session is missing date or start time."))
	return datetime.combine(getdate(session.get("session_date")), get_time(timeslot.get("start_time")))


def _validate_bookable_session(session, timeslot):
	if session.get("status") == "Cancelled":
		frappe.throw(_("Course session is cancelled."))
	if _course_session_has_started(session, timeslot):
		frappe.throw(_("Course session has already started."))


def _course_session_has_started(session, timeslot):
	session_start = _get_session_start(session, timeslot)
	current = now_datetime()
	if getattr(current, "tzinfo", None):
		current = current.replace(tzinfo=None)
	return session_start <= current


def _send_needs_review_alert(inquiry_doc, reason: str):
	recipients = _get_admin_alert_recipients()
	if not recipients:
		return

	try:
		sendmail_or_skip(
			action="inquiry_needs_review_alert",
			recipients=recipients,
			subject=_("Inquiry Needs Review: {0}").format(inquiry_doc.name),
			message=_build_needs_review_email(inquiry_doc, reason),
			delayed=True,
		)
	except Exception as exc:
		frappe.log_error(
			title="Inquiry Needs Review Alert Failed",
			message=json.dumps({"inquiry": inquiry_doc.name, "error": str(exc), "recipients": recipients}, default=str),
		)


def _get_admin_alert_recipients():
	configured = frappe.conf.get("qas_inquiry_admin_emails") or frappe.conf.get("qas_inquiry_admin_email")
	recipients = []
	if isinstance(configured, str):
		recipients.extend([email.strip() for email in configured.split(",") if email.strip()])
	elif isinstance(configured, (list, tuple, set)):
		recipients.extend([str(email).strip() for email in configured if str(email).strip()])
	if recipients:
		return sorted(set(recipients))

	role_users = frappe.get_all(
		"Has Role",
		filters={"role": ["in", sorted(ADMIN_ROLES)], "parenttype": "User"},
		fields=["parent"],
		distinct=True,
	)
	user_ids = [row.parent for row in role_users if row.parent]
	if not user_ids:
		return []
	users = frappe.get_all(
		"User",
		filters={"name": ["in", user_ids], "enabled": 1},
		fields=["email"],
	)
	return sorted({row.email for row in users if row.email and row.email != "Administrator"})


def _build_needs_review_email(inquiry_doc, reason: str):
	lines = [
		_("An inquiry needs manual review."),
		"",
		_("Inquiry: {0}").format(inquiry_doc.name),
		_("Type: {0}").format(inquiry_doc.inquiry_type or "-"),
		_("Reason: {0}").format(reason),
		_("Campus: {0}").format(inquiry_doc.campus or "-"),
		_("Appointment: {0} {1}").format(
			inquiry_doc.current_appointment_date or "-",
			inquiry_doc.current_appointment_time or "-",
		),
		_("Submitted form: {0}").format(inquiry_doc.submitted_form_name or "-"),
		_("Submitted session: {0}").format(inquiry_doc.submitted_class_session or "-"),
		_("Submitted trial date: {0}").format(inquiry_doc.submitted_trial_date or "-"),
		_("External submission: {0}").format(inquiry_doc.get("external_submission_id") or "-"),
		_("External form: {0}").format(inquiry_doc.get("external_form_id") or "-"),
		_("External serial: {0}").format(inquiry_doc.get("external_serial_number") or "-"),
		_("Source URL: {0}").format(inquiry_doc.get("source_url") or "-"),
		_("Parent: {0}").format(inquiry_doc.parent or "-"),
		_("Student: {0}").format(inquiry_doc.student or "-"),
		_("Contact: {0} / {1} / {2}").format(
			inquiry_doc.contact_name or "-",
			inquiry_doc.contact_email or "-",
			inquiry_doc.contact_phone or "-",
		),
	]
	return "<br>".join(frappe.utils.escape_html(line) for line in lines)


def _payment_waiting_minutes(doc):
	"""How long an unpaid booking request has waited; the browser cannot know the site clock."""
	if doc.get("status") != AWAITING_PAYMENT_STATUS or not doc.get("creation"):
		return None
	return max(int(time_diff_in_seconds(now_datetime(), doc.get("creation")) // 60), 0)


def _build_inquiry_payload(doc, include_campus_address=False):
	trial_invoice_status = get_trial_invoice_status(doc)
	payload = {
		"id": doc.name,
		"inquiry_id": doc.name,
		"inquiry_type": doc.inquiry_type,
		"source": doc.source,
		"webhook_source": doc.get("webhook_source"),
		"external_submission_id": doc.get("external_submission_id"),
		"external_form_id": doc.get("external_form_id"),
		"external_serial_number": doc.get("external_serial_number"),
		"external_submitted_at": _as_string(doc.get("external_submitted_at")),
		"source_url": doc.get("source_url"),
		"submission_data": _submission_data_rows(doc.get("raw_webhook_payload")),
		"status": doc.status,
		"campus": doc.campus,
		"parent": doc.parent,
		"student": doc.student,
		"contact_name": doc.contact_name,
		"contact_phone": doc.contact_phone,
		"contact_email": doc.contact_email,
		"submitted_form_name": doc.submitted_form_name,
		"submitted_student_name": doc.submitted_student_name,
		"submitted_student_dob": _as_string(doc.submitted_student_dob),
		"submitted_class_session": doc.submitted_class_session,
		"submitted_trial_date": _as_string(doc.submitted_trial_date),
		"requested_start_date": doc.get("requested_start_date"),
		"special_needs": doc.get("special_needs") or "",
		"channel": doc.get("channel") or "",
		"referral_source": doc.referral_source,
		"referral_detail": doc.referral_detail,
		"referral": referral_summary(doc),
		"preferred_course": doc.preferred_course,
		"course_session": doc.course_session,
		"current_appointment_date": _as_string(doc.current_appointment_date),
		"current_appointment_time": _as_string(doc.current_appointment_time),
		"review_reason": doc.review_reason,
		"requested_course_session": doc.get("requested_course_session"),
		"payment_pending": cint(doc.get("payment_pending")),
		"payment_completed_at": _as_string(doc.get("payment_completed_at")),
		"received_at": _as_string(doc.get("creation")),
		"waiting_minutes": _payment_waiting_minutes(doc),
		"confirmation_status": doc.confirmation_status,
		"reminder_status": doc.reminder_status,
		"trial_invoice": trial_invoice_status.get("trial_invoice") or doc.trial_invoice,
		"trial_invoice_status": trial_invoice_status.get("trial_invoice_status"),
		"trial_invoice_message": trial_invoice_status.get("trial_invoice_message"),
		"converted_trial_inquiry": doc.get("converted_trial_inquiry"),
		"converted_enrollment": doc.converted_enrollment,
		"converted_invoice": doc.get("converted_invoice"),
		"inactive_reason": doc.inactive_reason,
	}
	if include_campus_address:
		payload["campus_address"] = _get_campus_address(doc.campus)
	return payload


def _submission_data_rows(raw_payload):
	if not raw_payload:
		return []
	if isinstance(raw_payload, str):
		try:
			raw_payload = json.loads(raw_payload)
		except (TypeError, json.JSONDecodeError):
			return []
	if not isinstance(raw_payload, dict):
		return []

	rows = []
	for key, value in raw_payload.items():
		if _submission_data_key_is_hidden(key):
			continue
		_append_submission_data_rows(rows, _submission_data_label(key), value)
	return rows


def _append_submission_data_rows(rows, label, value):
	if isinstance(value, dict):
		visible_items = [(key, item) for key, item in value.items() if not _submission_data_key_is_hidden(key)]
		if not visible_items:
			rows.append({"label": label, "value": "-"})
			return
		for key, item in visible_items:
			_append_submission_data_rows(rows, f"{label} · {_submission_data_label(key)}", item)
		return
	if isinstance(value, (list, tuple)):
		if not value:
			rows.append({"label": label, "value": "-"})
			return
		if any(isinstance(item, (dict, list, tuple)) for item in value):
			for index, item in enumerate(value, start=1):
				_append_submission_data_rows(rows, f"{label} · {index}", item)
			return
		rows.append({"label": label, "value": ", ".join(_submission_data_value(item) for item in value)})
		return
	rows.append({"label": label, "value": _submission_data_value(value)})


def _submission_data_key_is_hidden(key):
	key = str(key or "").strip().lower()
	return key.startswith("_") or any(
		marker in key
		for marker in ("token", "secret", "signature", "authorization", "password", "cookie", "csrf")
	)


def _submission_data_label(key):
	return re.sub(r"[_-]+", " ", str(key or "")).strip() or "Field"


def _submission_data_value(value):
	if value is None or value == "":
		return "-"
	if isinstance(value, bool):
		return "Yes" if value else "No"
	return str(value)


def _get_campus_address(campus):
	if not campus:
		return ""
	return str(frappe.db.get_value("Campus", campus, "address") or "").strip()


def _get_note_payloads(inquiry):
	fields = ["name", "student", "note", "author", "edited_at", "creation"]
	meta = frappe.get_meta("Inquiry Note")
	for fieldname in ("note_type", "source_doctype", "source_document"):
		if meta.has_field(fieldname):
			fields.append(fieldname)
	return [
		{
			"id": row.name,
			"student": row.student,
			"note": row.note,
			"author": row.author,
			"edited_at": _as_string(row.edited_at),
			"creation": _as_string(row.creation),
			"note_type": row.get("note_type") or "Manual",
			"source_doctype": row.get("source_doctype"),
			"source_document": row.get("source_document"),
		}
		for row in frappe.get_all(
			"Inquiry Note",
			filters={"inquiry": inquiry},
			fields=fields,
			order_by="creation desc",
		)
	]


def _validate_exists(doctype: str, name: str, message):
	if not frappe.db.exists(doctype, name):
		frappe.throw(message)


def _set_if_field(doc, fieldname: str, value):
	if value in (None, ""):
		return
	if doc.meta.has_field(fieldname):
		doc.set(fieldname, value)


def _safe_json_dumps(value):
	if value is None:
		return None
	try:
		return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)
	except TypeError:
		return json.dumps(str(value), ensure_ascii=False)


def _parse_datetime_value(value):
	if not value:
		return None
	if hasattr(value, "year") and hasattr(value, "month") and hasattr(value, "hour"):
		return value.replace(tzinfo=None) if getattr(value, "tzinfo", None) else value

	value = str(value).strip()
	if not value:
		return None
	for fmt in (
		"%Y-%m-%d %H:%M:%S",
		"%Y-%m-%d %H:%M",
		"%Y-%m-%dT%H:%M:%S",
		"%Y-%m-%dT%H:%M",
		"%m/%d/%Y %H:%M:%S",
		"%m/%d/%Y %H:%M",
		"%d/%m/%Y %H:%M:%S",
		"%d/%m/%Y %H:%M",
	):
		try:
			return datetime.strptime(value, fmt)
		except ValueError:
			pass
	try:
		parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
		return parsed.replace(tzinfo=None) if getattr(parsed, "tzinfo", None) else parsed
	except ValueError:
		return None


def _get_payload(payload=None):
	if payload is not None:
		if isinstance(payload, str):
			try:
				return json.loads(payload)
			except json.JSONDecodeError:
				frappe.throw(_("Payload must be valid JSON."))
		return payload if isinstance(payload, dict) else {}

	request = getattr(frappe.local, "request", None)
	if request:
		json_payload = request.get_json(silent=True)
		if isinstance(json_payload, dict):
			return json_payload
	if frappe.form_dict:
		return dict(frappe.form_dict)
	return {}


def _as_string(value):
	if value is None:
		return None
	return str(value)
