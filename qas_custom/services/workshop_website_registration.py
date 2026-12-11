"""Website Workshop registration: Offering IDs in, Workshop Enrollments and a Draft invoice out.

The website sends parent, child and the selected Workshop Offering IDs. It never
sends prices. This module only registers; the Workshop pricing engine prices.

Every submission becomes one ``Workshop Registration`` Inquiry (the audit
record). Anything that is not certain sends the Inquiry to Needs Review and
creates no family, student, enrollment or invoice. A complete registration is
created in one savepoint: a failure part-way rolls all of it back.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import cint, flt, getdate, validate_email_address

from qas_custom.services import inquiry as inquiries


INQUIRY_TYPE = "Workshop Registration"
SOURCE = "Website Workshop Form"
BRISBANE = ZoneInfo("Australia/Brisbane")
PAYLOAD_FIELDS = (
	"external_submission_id", "parent_name", "email", "phone", "student_name", "date_of_birth",
	"offerings", "notes", "submitted_at", "source_url", "form_id", "form_answers",
)


class ReviewRequired(Exception):
	"""The submission needs a person. Infrastructure errors must still fail the request."""

	def __init__(self, reason, result=None):
		super().__init__(reason)
		self.result = result or {}


# Public entry point

def create_registration(payload=None):
	payload = inquiries._get_payload(payload)
	inquiries._validate_webhook_token(payload)
	key = str(payload.get("external_submission_id") or "").strip()
	email = str(payload.get("email") or "").strip().lower()
	parent_name = str(payload.get("parent_name") or "").strip()
	if not key or len(key) > 120:
		frappe.throw("A stable external_submission_id of at most 120 characters is required.")
	if not email or not parent_name:
		frappe.throw("Parent name and email are required.")
	validate_email_address(email, throw=True)

	existing = _existing_submission(key, email)
	if existing:
		return existing

	doc = _new_inquiry(payload, key, email, parent_name)
	frappe.db.savepoint("workshop_submission")
	try:
		doc.insert(ignore_permissions=True)
	except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
		frappe.db.rollback(save_point="workshop_submission")
		existing = _existing_submission(key, email)
		if existing:
			return existing
		raise
	# Workshops have no appointment, but Frappe fills every empty Time field with
	# the current time on insert; the admin portal would show it as a booking time.
	frappe.db.set_value("Inquiry", doc.name, "current_appointment_time", None, update_modified=False)
	doc.current_appointment_time = None

	frappe.db.savepoint("workshop_registration")
	try:
		plan = plan_registration(payload, email=email)
		_complete(doc, plan, payload)
	except ReviewRequired as error:
		frappe.db.rollback(save_point="workshop_registration")
		_mark_review(doc, str(error), error.result)
	except frappe.ValidationError as error:
		# A business rule failed while writing (for example the Workshop Fee item
		# is missing, or capacity was taken a moment ago). Nothing partial remains.
		frappe.db.rollback(save_point="workshop_registration")
		_mark_review(doc, "Automatic registration failed: {0}".format(_plain(error)))

	from qas_custom.modules.notifications.inquiry_admin_notifications import queue_inquiry_admin_notification

	queue_inquiry_admin_notification(doc)
	return response(doc)


def response(doc, duplicate=False):
	result = _result(doc)
	if doc.status == "Converted" and doc.get("converted_invoice"):
		return {
			"status": "enrolled",
			"duplicate": duplicate,
			"inquiry": doc.name,
			"workshop_enrollments": result.get("workshop_enrollments") or [],
			"invoice": doc.converted_invoice,
			"invoice_total": flt(result.get("invoice_total")),
		}
	return {
		"status": "needs_review",
		"duplicate": duplicate,
		"inquiry": doc.name,
		"review_reason": doc.get("review_reason") or "",
	}


# Planning: read only, raises ReviewRequired

def plan_registration(payload, *, email):
	student_name = re.sub(r"\s+", " ", str(payload.get("student_name") or "")).strip()
	if not student_name:
		raise ReviewRequired("Student name is missing.")
	dob = _parse_date(payload.get("date_of_birth"))
	if not dob:
		raise ReviewRequired("Student date of birth is missing or is not a valid YYYY-MM-DD date.")
	pricing_date = brisbane_date(payload.get("submitted_at"))
	if not pricing_date:
		raise ReviewRequired("submitted_at is missing or is not a valid ISO date and time.")
	if dob >= pricing_date:
		raise ReviewRequired("Student date of birth {0} is not before the submission date.".format(dob))

	offering_ids = _offering_ids(payload.get("offerings"))
	if not offering_ids:
		raise ReviewRequired("No Workshop was selected.")
	offerings, sessions = _load_offerings(offering_ids)

	family = match_family(email)
	student = match_student(family, student_name, dob) if family else None
	if not student:
		_assert_student_name_available(student_name, dob)

	reasons = []
	for offering_id in offering_ids:
		offering = offerings.get(offering_id)
		if not offering:
			reasons.append('Workshop Offering "{0}" was not found.'.format(offering_id))
			continue
		label = _offering_label(offering, sessions.get(offering_id))
		if offering.status != "Open":
			reasons.append("{0} is {1}, not Open.".format(label, offering.status))
			continue
		if not sessions.get(offering_id):
			reasons.append("{0} has no scheduled Session.".format(label))
			continue
		age = age_on(dob, sessions[offering_id][0].session_date)
		minimum, maximum = cint(offering.minimum_age), cint(offering.maximum_age)
		if minimum and age < minimum:
			reasons.append("Age {0} is below minimum {1} for {2}.".format(age, minimum, label))
		if maximum and age > maximum:
			reasons.append("Age {0} is above maximum {1} for {2}.".format(age, maximum, label))
	if reasons:
		raise ReviewRequired(" ".join(reasons))

	duplicates = []
	if student:
		booked = set(frappe.get_all(
			"Workshop Enrollment",
			filters={"student": student, "workshop_offering": ["in", offering_ids], "status": ["in", ["Planned", "Active"]]},
			pluck="workshop_offering",
		))
		duplicates = [name for name in offering_ids if name in booked]
	to_enroll = [name for name in offering_ids if name not in duplicates]
	if not to_enroll:
		raise ReviewRequired(
			"{0} is already registered for every selected Workshop: {1}.".format(
				student_name, ", ".join(_offering_label(offerings[n], sessions[n]) for n in duplicates)
			),
			{"skipped_duplicates": duplicates},
		)

	for name in to_enroll:
		capacity = cint(offerings[name].capacity)
		if capacity and frappe.db.count(
			"Workshop Enrollment", {"workshop_offering": name, "status": ["in", ["Planned", "Active"]]}
		) >= capacity:
			reasons.append("{0} is full (capacity {1}).".format(_offering_label(offerings[name], sessions[name]), capacity))
	reasons.extend(overlap_reasons(to_enroll, offerings, sessions))
	if reasons:
		raise ReviewRequired(" ".join(reasons))

	return {
		"family": family,
		"student": student,
		"student_name": student_name,
		"date_of_birth": dob,
		"pricing_date": pricing_date,
		"offerings": to_enroll,
		"skipped_duplicates": duplicates,
		"campus": _single_campus([offerings[name] for name in to_enroll]),
	}


def match_family(email):
	"""Parent/Family for this email (case-insensitive): None for a new family,
	or raise when it matches more than one family."""
	users = set(frappe.get_all("User", filters={"name": email}, pluck="name"))
	users.update(frappe.get_all("User", filters={"email": email}, pluck="name"))
	families = set()
	if users:
		families.update(frappe.get_all("Parent", filters={"linked_user": ["in", list(users)]}, pluck="name"))
	customers = frappe.get_all("Customer", filters={"email_id": email}, pluck="name") if frappe.db.has_column("Customer", "email_id") else []
	if customers and frappe.db.has_column("Parent", "customer"):
		families.update(frappe.get_all("Parent", filters={"customer": ["in", customers]}, pluck="name"))
	if len(families) > 1:
		raise ReviewRequired("Email matches {0} families: {1}.".format(len(families), ", ".join(sorted(families))))
	return next(iter(families), None)


def match_student(family, student_name, dob):
	wanted = inquiries._normalize_student_identity_name(student_name)
	rows = frappe.get_all(
		"Student", filters={"guardian": family}, fields=["name", "student_name", "date_of_birth"], limit_page_length=0
	)
	same_name = [row for row in rows if inquiries._normalize_student_identity_name(row.student_name) == wanted]
	if not same_name:
		return None
	exact = [row for row in same_name if row.date_of_birth and getdate(row.date_of_birth) == dob]
	if len(exact) == 1:
		return exact[0].name
	if len(exact) > 1:
		raise ReviewRequired('More than one student named "{0}" with date of birth {1} in family {2}.'.format(student_name, dob, family))
	recorded = ", ".join(str(getdate(row.date_of_birth)) if row.date_of_birth else "none" for row in same_name)
	if not any(row.date_of_birth for row in same_name):
		raise ReviewRequired('Student "{0}" found but has no date of birth in the system (form: {1}).'.format(student_name, dob))
	raise ReviewRequired('Student "{0}" found but date of birth differs (system: {1}, form: {2}).'.format(student_name, recorded, dob))


def _assert_student_name_available(student_name, dob):
	"""Student IDs are "{student_name}-{date_of_birth}" site-wide, so a same-named
	child born the same day in another family would collide on insert."""
	existing = "{0}-{1}".format(student_name, dob)
	if frappe.db.exists("Student", existing):
		guardian = frappe.db.get_value("Student", existing, "guardian")
		raise ReviewRequired(
			'A student "{0}" born {1} already exists in another family ({2}, {3}).'.format(student_name, dob, existing, guardian)
		)


def age_on(dob, on_date):
	on_date = getdate(on_date)
	return on_date.year - dob.year - ((on_date.month, on_date.day) < (dob.month, dob.day))


def overlap_reasons(names, offerings, sessions):
	reasons = []
	names = list(names)
	for index, first in enumerate(names):
		for second in names[index + 1:]:
			for a in sessions.get(first) or []:
				clash = next((
					b for b in sessions.get(second) or []
					if getdate(a.session_date) == getdate(b.session_date)
					and _time(a.start_time) < _time(b.end_time) and _time(b.start_time) < _time(a.end_time)
				), None)
				if clash:
					reasons.append("{0} and {1} overlap on {2}.".format(
						offerings[first].title, offerings[second].title, _day(a.session_date)
					))
					break
	return reasons


def brisbane_date(value):
	if not value:
		return None
	text = str(value).strip()
	try:
		parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
	except ValueError:
		return None
	if parsed.tzinfo is None:
		return parsed.date()
	return parsed.astimezone(BRISBANE).date()


# Writing: one savepoint, owned by create_registration

def _complete(doc, plan, payload):
	from qas_custom.modules.billing.commands import run_invoice_mutation_as_administrator
	from qas_custom.modules.workshop.invoicing import invoice_workshop_enrollments
	from qas_custom.services.workshops import activate_workshop_enrollment

	parent = plan["family"]
	if not parent:
		parent = inquiries._resolve_parent(
			{"email": doc.contact_email, "parent_name": doc.contact_name, "phone": doc.contact_phone},
			INQUIRY_TYPE,
		)
		if not parent:
			frappe.throw("Could not create the Parent / Family for this email.")
	else:
		frappe.db.sql("SELECT name FROM `tabParent` WHERE name=%s FOR UPDATE", (parent,))
	frappe.db.sql(
		"SELECT name FROM `tabWorkshop Offering` WHERE name IN %s FOR UPDATE", (tuple(plan["offerings"]),)
	)

	student = plan["student"] or _create_student(parent, plan["student_name"], plan["date_of_birth"])

	def enroll_and_invoice():
		# The webhook runs as Guest. Activation, attendance and invoicing read
		# Accounts, Items and Customers through ERPNext permission checks, so this
		# block (and only this block, after the secret and every check passed)
		# runs as Administrator, like the Direct Enrollment invoice mutations.
		enrollments = []
		for offering in plan["offerings"]:
			enrollment = frappe.get_doc({
				"doctype": "Workshop Enrollment",
				"workshop_offering": offering,
				"student": student,
				"parent": parent,
				"status": "Planned",
				"enrollment_date": plan["pricing_date"],
			})
			enrollment.insert(ignore_permissions=True)
			activate_workshop_enrollment(enrollment)
			enrollments.append(enrollment)
		billed = invoice_workshop_enrollments(enrollments, pricing_source="website {0}".format(doc.name))
		return enrollments, billed

	enrollments, billed = run_invoice_mutation_as_administrator(enroll_and_invoice)
	invoice, pricing = billed["invoice"], billed["pricing"]

	doc.reload()
	doc.parent = parent
	doc.student = student
	doc.status = "Converted"
	doc.review_reason = None
	doc.converted_enrollment = _short_list([row.name for row in enrollments])
	doc.converted_invoice = invoice.name
	doc.workshop_registration_result = json.dumps({
		"status": "enrolled",
		"workshop_enrollments": [row.name for row in enrollments],
		"invoice": invoice.name,
		"invoice_total": flt(invoice.grand_total),
		"pricing_date": str(plan["pricing_date"]),
		"skipped_duplicates": plan["skipped_duplicates"],
		"applied_bundles": pricing["applied_bundles"],
		"pricing": {"subtotal": pricing["subtotal"], "adjustments": pricing["adjustments"], "lines": pricing["lines"]},
	}, ensure_ascii=False, default=str)
	doc.save(ignore_permissions=True)
	_add_notes(doc, plan, payload, invoice)


def _create_student(parent, student_name, dob):
	student = frappe.new_doc("Student")
	student.student_name = student_name
	student.guardian = parent
	student.date_of_birth = dob
	student.status = "Inactive"
	student.flags.ignore_permissions = True
	try:
		student.insert()
	except frappe.DuplicateEntryError:
		raise ReviewRequired('A student "{0}" born {1} already exists in another family.'.format(student_name, dob))
	return student.name


def _add_notes(doc, plan, payload, invoice):
	from qas_custom.modules.inquiry.notes import add_system_note

	summary = "Website Workshop registration created {0} enrollment(s) and Draft invoice {1} (total {2}).".format(
		len(plan["offerings"]), invoice.name, flt(invoice.grand_total)
	)
	if plan["skipped_duplicates"]:
		summary += " Already registered, skipped: {0}.".format(", ".join(plan["skipped_duplicates"]))
	add_system_note(doc, summary, source_doctype="Sales Invoice", source_document=invoice.name)
	notes = str(payload.get("notes") or "").strip()
	if notes:
		add_system_note(doc, "Parent note: {0}".format(notes[:2000]))


def _mark_review(doc, reason, result=None):
	doc.reload()
	doc.status = "Needs Review"
	doc.review_reason = reason[:1000]
	doc.workshop_registration_result = json.dumps(
		dict(result or {}, status="needs_review", review_reason=doc.review_reason), ensure_ascii=False, default=str
	)
	doc.save(ignore_permissions=True)
	notes = str(_raw(doc).get("notes") or "").strip()
	if notes:
		from qas_custom.modules.inquiry.notes import add_system_note

		add_system_note(doc, "Parent note: {0}".format(notes[:2000]))


# Helpers

def _new_inquiry(payload, key, email, parent_name):
	doc = frappe.new_doc("Inquiry")
	doc.inquiry_type = INQUIRY_TYPE
	doc.status = "Needs Review"
	doc.source = SOURCE
	doc.webhook_source = SOURCE
	doc.flags.defer_admin_notification = True
	doc.external_submission_id = key
	doc.external_form_id = str(payload.get("form_id") or "")[:140]
	doc.source_url = str(payload.get("source_url") or "")[:140] or None
	submitted = payload.get("submitted_at")
	try:
		parsed = datetime.fromisoformat(str(submitted).replace("Z", "+00:00")) if submitted else None
		doc.external_submitted_at = parsed.astimezone(BRISBANE).replace(tzinfo=None) if parsed and parsed.tzinfo else parsed
	except ValueError:
		doc.external_submitted_at = None
	safe = {field: payload[field] for field in PAYLOAD_FIELDS if field in payload}
	doc.raw_webhook_payload = json.dumps(_safe_answers(safe), ensure_ascii=False, default=str)
	doc.contact_name = parent_name
	doc.contact_email = email
	doc.contact_phone = str(payload.get("phone") or "").strip()
	doc.submitted_student_name = str(payload.get("student_name") or "").strip()[:140]
	doc.submitted_student_dob = _parse_date(payload.get("date_of_birth"))
	doc.submitted_form_name = "Website Workshop registration"
	doc.submitted_class_session = ", ".join(_offering_ids(payload.get("offerings")))[:140]
	doc.confirmation_status = doc.reminder_status = "Not Required"
	doc.review_reason = "Processing website Workshop registration."
	doc.campus = _single_campus(_offering_campus_rows(_offering_ids(payload.get("offerings"))))
	return doc


def _offering_campus_rows(offering_ids):
	if not offering_ids:
		return []
	return frappe.get_all("Workshop Offering", filters={"name": ["in", offering_ids]}, fields=["name", "campus"])


def _single_campus(rows):
	"""The campus shared by every selected Offering, so admins can filter by campus."""
	campuses = {row.get("campus") for row in rows}
	return campuses.pop() if len(campuses) == 1 and None not in campuses else None


def _existing_submission(key, email):
	name = frappe.db.get_value("Inquiry", {"external_submission_id": key}, "name", for_update=True)
	if not name:
		return None
	doc = frappe.get_doc("Inquiry", name)
	if doc.inquiry_type != INQUIRY_TYPE or (doc.contact_email or "").lower() != email:
		frappe.throw("Submission ID is already used by another application.")
	return response(doc, duplicate=True)


def _load_offerings(offering_ids):
	rows = frappe.get_all(
		"Workshop Offering",
		filters={"name": ["in", offering_ids]},
		fields=["name", "title", "status", "campus", "capacity", "minimum_age", "maximum_age"],
		limit_page_length=0,
	)
	sessions = {}
	for row in frappe.get_all(
		"Workshop Session",
		filters={"workshop_offering": ["in", offering_ids], "status": ["!=", "Cancelled"]},
		fields=["workshop_offering", "session_date", "start_time", "end_time"],
		order_by="session_date asc, start_time asc",
		limit_page_length=0,
	):
		sessions.setdefault(row.workshop_offering, []).append(row)
	return {row.name: row for row in rows}, sessions


def _offering_ids(value):
	if isinstance(value, str):
		text = value.strip()
		if text.startswith("["):
			try:
				value = json.loads(text)
			except json.JSONDecodeError:
				value = []
		else:
			value = [part for part in re.split(r"[,\s]+", text) if part]
	if not isinstance(value, (list, tuple)):
		return []
	result = []
	for item in value:
		name = str(item or "").strip()
		if name and name not in result:
			result.append(name)
	return result


def _offering_label(offering, sessions):
	if not sessions:
		return offering.title
	from qas_custom.modules.workshop.invoicing import format_session_dates

	return "{0} ({1})".format(offering.title, format_session_dates([row.session_date for row in sessions]))


def _parse_date(value):
	text = str(value or "").strip()
	if not text:
		return None
	try:
		parsed = date.fromisoformat(text[:10])
	except ValueError:
		match = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", text)
		if not match:
			return None
		try:
			parsed = date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
		except ValueError:
			return None
	return parsed


def _time(value):
	if isinstance(value, time):
		return value
	if hasattr(value, "total_seconds"):
		seconds = int(value.total_seconds())
		return time(seconds // 3600 % 24, seconds // 60 % 60, seconds % 60)
	parts = [int(part) for part in str(value).split(":")[:3]]
	while len(parts) < 3:
		parts.append(0)
	return time(*parts)


def _day(value):
	value = getdate(value)
	return f"{value:%a} {value.day} {value:%b %Y}"


def _short_list(names):
	text = ", ".join(names)
	if len(text) <= 140:
		return text
	return "{0} +{1} more".format(names[0], len(names) - 1)


def _result(doc):
	try:
		return json.loads(doc.get("workshop_registration_result") or "{}") or {}
	except (TypeError, ValueError):
		return {}


def _raw(doc):
	try:
		return json.loads(doc.get("raw_webhook_payload") or "{}") or {}
	except (TypeError, ValueError):
		return {}


def _safe_answers(value):
	if isinstance(value, dict):
		return {
			key: _safe_answers(item)
			for key, item in value.items()
			if not any(word in str(key).lower() for word in ("secret", "token", "password", "authorization", "api_key"))
		}
	if isinstance(value, list):
		return [_safe_answers(item) for item in value]
	return value


def _plain(error):
	text = re.sub(r"<[^>]+>", "", str(error or "")).strip()
	return text or error.__class__.__name__
