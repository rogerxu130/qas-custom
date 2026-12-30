"""Pay-first trial bookings: checkout entry, booking after payment, staff actions.

An unpaid booking keeps course_session empty, so it never holds a class place.
The wanted class is in requested_course_session until payment is received.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import frappe
from frappe import _
from frappe.utils import (
	add_to_date, cint, escape_html, format_time, formatdate, get_datetime, get_datetime_in_timezone,
	get_time, get_url, getdate, now_datetime,
)

from qas_custom.modules.billing.store_credit import get_invoice_payable_amount
from qas_custom.services import trial_forms

AWAITING = "Awaiting Payment"
NEEDS_REVIEW = "Needs Review"
PAYABLE_STATUSES = {AWAITING, "Booked", "Rescheduled", NEEDS_REVIEW}
STRIPE_PAID = ("Paid", "Test Paid")
STRIPE_UNRESOLVED = ("Needs Review", "Retry")
LINK_DAYS = 30
PAY_KEY_HOURS = 2
RESUME_HOURS = 24  # A Stripe Checkout page also closes after 24 hours.
SCHOOL_PHONE = "0422 688 077"
REMINDER_AFTER_MINUTES = 30
REMINDER_MAX_AGE_HOURS = 24
POLICY_TEXT = (
	"Plans change? You can reschedule free any time before your class, "
	"or cancel up to 48 hours before for a full refund."
)


# --- Rules -----------------------------------------------------------------

def class_has_passed(date, start_time=None):
	if not date:
		return False
	start = datetime.combine(getdate(date), get_time(start_time) if start_time else get_time("23:59:59"))
	return start <= get_datetime_in_timezone("Australia/Brisbane").replace(tzinfo=None)


def intake_block_reason(*, parent, student, campus, course, date, time, course_session, inquiry=None):
	"""Why this request must not be charged, or None. A wrong class time is not a reason."""
	from qas_custom.modules.billing.commands import get_trial_class_fee
	from qas_custom.services.class_attendance import get_student_session_attendance_entry

	if not parent or not student:
		return _("Online payment was not offered: the family or student details are incomplete.")
	if not course or get_trial_class_fee(course) <= 0:
		return _("Online payment was not offered: the course or its Trial Class Fee could not be identified.")
	if class_has_passed(date, time):
		return _("Online payment was not offered: the requested class date has already passed.")
	if course_session:
		existing = get_student_session_attendance_entry(student, course_session)
		if existing and existing.get("status") != "Cancelled":
			return _("Online payment was not offered: this student is already listed for the requested class.")
	if date and time and frappe.db.exists("Inquiry", {
		"name": ["!=", inquiry or ""], "inquiry_type": "Trial Lesson", "student": student,
		"preferred_course": course, "campus": campus or "",
		"current_appointment_date": date, "current_appointment_time": time,
		"payment_completed_at": ["is", "set"], "status": ["not in", ["Cancelled", "Inactive"]],
	}):
		return _("Online payment was not offered: this student has already paid for the same class.")
	return None


def payment_block_reason(doc):
	if not cint(doc.get("payment_pending")):
		return _("This booking is not waiting for payment.")
	if doc.get("status") not in PAYABLE_STATUSES:
		return _("This booking is closed, so its payment link no longer works.")
	return intake_block_reason(
		parent=doc.get("parent"), student=doc.get("student"), campus=doc.get("campus"),
		course=doc.get("preferred_course"), date=doc.get("current_appointment_date"),
		time=doc.get("current_appointment_time"), inquiry=doc.get("name"),
		# Once staff have booked the class, the student's own place is not a duplicate.
		course_session=None if doc.get("course_session") else doc.get("requested_course_session"),
	)


# --- Signed links ----------------------------------------------------------

def _signature(encoded):
	from qas_custom.services.stripe_trial_payments import settings

	config = settings()
	key = config.get_password("signing_secret", raise_exception=False) if config else None
	if not key:
		frappe.throw(_("Online payment is not available."))
	return hmac.new(key.encode(), b"qas-trial-checkout:" + encoded.encode(), hashlib.sha256).hexdigest()


def sign_link_token(inquiry, expires=None):
	payload = json.dumps([inquiry, expires or int(time.time()) + LINK_DAYS * 86400], separators=(",", ":"))
	encoded = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
	return f"{encoded}.{_signature(encoded)}"


def read_link_token(token):
	"""The Inquiry a link was issued for, or None."""
	try:
		encoded, signature = str(token or "").split(".")
		if len(encoded) > 500 or not hmac.compare_digest(signature.encode(), _signature(encoded).encode()):
			return None
		inquiry, expires = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
		return inquiry if int(expires) >= int(time.time()) else None
	except (ValueError, TypeError):
		return None


def resume_token(inquiry):
	"""Kept in a cookie of this site, so the website never handles a payment key."""
	return sign_link_token(inquiry, int(time.time()) + RESUME_HOURS * 3600)


def link_url(inquiry):
	return get_url("/api/method/qas_custom.api.trial_checkout.start") + "?" + urlencode({"t": sign_link_token(inquiry)})


def _with_query(url, **values):
	parts = urlsplit(url)
	query = [pair for pair in parse_qsl(parts.query, keep_blank_values=True) if pair[0] not in values]
	return urlunsplit(parts._replace(query=urlencode(query + list(values.items()))))


# --- Parent entry ----------------------------------------------------------

def find_entry(form=None, sid=None, pay_key=None, token=None):
	"""Return (inquiry, may_arrive_soon). A wrong key looks the same as a missing booking."""
	if token:
		return read_link_token(token), False
	form, sid = str(form or "").strip(), str(sid or "").strip()
	if (not trial_forms.pay_first_route(form) or not re.fullmatch(r"[0-9]{1,20}", sid)
		or not trial_forms.pay_key_hash(pay_key)):
		return None, False
	row = frappe.db.get_value(
		"Inquiry", {"external_submission_id": f"fluent_form:{form}:{sid}"}, ["name", "pay_key_hash", "creation"], as_dict=True
	)
	if row and trial_forms.pay_key_matches(pay_key, row.pay_key_hash):
		# WordPress keeps the key with the submission, so it only works for the first visit.
		expired = get_datetime(row.creation) < add_to_date(now_datetime(), hours=-PAY_KEY_HOURS)
		return (None if expired else row.name), False
	return None, True


def begin_payment(inquiry, client_ip=None, user_agent=None):
	"""The address to send the parent to, or None when staff must follow up."""
	try:
		with frappe.cache.lock(f"qas-trial-checkout:{inquiry}", timeout=180, blocking_timeout=20):
			# Read what the previous holder of the lock committed.
			frappe.db.rollback()
			return _begin_payment(inquiry, client_ip, user_agent)
	except Exception:
		frappe.db.rollback()
		frappe.clear_messages()
		frappe.log_error(title="QAS trial checkout could not start", message=f"Inquiry: {inquiry}\n{frappe.get_traceback()}")
		frappe.db.commit()
		return None


def _begin_payment(inquiry, client_ip, user_agent):
	from qas_custom.services import stripe_trial_payments as payments

	if not frappe.db.exists("Inquiry", inquiry):
		return None
	doc = frappe.get_doc("Inquiry", inquiry)
	route = trial_forms.pay_first_route(doc.get("external_form_id"))
	if not route or not trial_forms.is_pay_first(doc):
		return None
	if doc.get("payment_completed_at"):
		return _success_url(route.success_url, _paid_attempt(doc.get("trial_invoice")))
	state, attempt = _stripe_state(doc.get("trial_invoice"))
	if state == "paid":
		return _success_url(route.success_url, attempt)
	if state == "unresolved" or payment_block_reason(doc):
		return None

	frappe.db.set_value("Inquiry", inquiry, {
		"payment_client_ip": str(client_ip or "")[:140],
		"payment_client_user_agent": str(user_agent or "")[:500],
	}, update_modified=False)
	frappe.db.commit()
	invoice_name = ensure_invoice(inquiry)
	if not invoice_name:
		return None
	invoice = frappe.get_doc("Sales Invoice", invoice_name)
	if payments.cents(get_invoice_payable_amount(invoice)) <= 0:
		complete_paid_inquiry(inquiry)
		return _success_url(route.success_url, None)
	config = payments.settings()
	if not payments.eligible(invoice, config):
		frappe.throw(_("Trial Invoice {0} is not available for Stripe payment.").format(invoice_name))

	def return_urls(new_attempt):
		return _success_url(route.success_url, new_attempt), route.cancel_url

	return payments.open_checkout(invoice, config, return_urls=return_urls)["url"]


def _success_url(url, attempt):
	# Without a Stripe payment there is no eid, so the website must not report a Purchase.
	if not attempt:
		return url
	return _with_query(url, eid=attempt.name, value=f"{cint(attempt.amount_cents) / 100:.2f}")


def _paid_attempt(invoice):
	rows = frappe.get_all(
		"QAS Stripe Payment", filters={"invoice": invoice, "status": ["in", STRIPE_PAID]},
		fields=["name", "amount_cents"], order_by="creation desc", limit_page_length=1,
	) if invoice else []
	return rows[0] if rows else None


def _stripe_state(invoice):
	"""Ask Stripe about an open Checkout, because its webhook can be late or failing."""
	from qas_custom.services import stripe_trial_payments as payments

	if not invoice:
		return "none", None
	attempts = frappe.get_all(
		"QAS Stripe Payment", filters={"invoice": invoice, "status": ["!=", "Expired"]},
		fields=["name", "status", "amount_cents", "checkout_session", "mode"], order_by="creation desc", limit_page_length=5,
	)
	for row in attempts:
		if row.status in STRIPE_PAID:
			return "paid", row
	for row in attempts:
		if row.status in STRIPE_UNRESOLVED:
			return "unresolved", row
	config = payments.settings()
	for row in attempts:
		if row.checkout_session and config and row.mode == config.mode:
			session = payments.stripe_request(config, "GET", "checkout/sessions/" + row.checkout_session)
			if session.get("payment_status") == "paid" or session.get("status") == "complete":
				return "paid", row
	return "none", None


def ensure_invoice(inquiry):
	"""Issue (or find) the submitted invoice. None if staff cancelled or are editing it."""
	from qas_custom.services.trial_invoice import create_pay_first_invoice

	original_user = frappe.session.user
	try:
		frappe.set_user("Administrator")
		result = create_pay_first_invoice(inquiry)
	finally:
		frappe.set_user(original_user)
	name = result.get("trial_invoice")
	if not name or cint(frappe.db.get_value("Sales Invoice", name, "docstatus")) != 1:
		return None
	return name


# --- After payment ---------------------------------------------------------

def capture_payment_entry_submit(doc, method=None):
	"""Every way of recording a payment submits a Payment Entry, so this covers them all."""
	try:
		invoices = sorted({
			row.reference_name for row in (doc.get("references") or [])
			if row.reference_doctype == "Sales Invoice" and row.reference_name
		})
		if not invoices:
			return
		for inquiry in frappe.get_all(
			"Inquiry", filters={"trial_invoice": ["in", invoices], "payment_pending": 1}, pluck="name"
		):
			frappe.enqueue(
				"qas_custom.services.trial_checkout.complete_paid_inquiry", queue="short", timeout=300,
				enqueue_after_commit=True, job_id=f"qas-trial-paid-{inquiry}", deduplicate=True, inquiry=inquiry,
			)
	except Exception:
		# The scheduled recovery finishes the booking; accounting must not fail here.
		frappe.log_error(title="QAS paid trial booking could not be queued", message=frappe.get_traceback())


def complete_paid_inquiry(inquiry):
	"""Book the class of a paid request, or hand it to staff. Safe to repeat."""
	original_user = frappe.session.user
	try:
		frappe.set_user("Administrator")
		# A repeated failure to book must still leave staff a paid request to arrange.
		for number, book in enumerate((True, True, False)):
			frappe.db.rollback()
			try:
				result = _complete_paid_inquiry(inquiry, book)
				frappe.db.commit()
				break
			except Exception:
				frappe.db.rollback()
				frappe.clear_messages()
				if not book:
					raise
				if number:
					frappe.log_error(title="QAS paid trial could not be booked", message=f"Inquiry: {inquiry}\n{frappe.get_traceback()}")
					frappe.db.commit()
	finally:
		frappe.set_user(original_user)
	if result in ("booked", "review", "flagged"):
		try:
			# Paid another way: do not leave a payable Stripe page open.
			expire_open_checkouts(frappe.db.get_value("Inquiry", inquiry, "trial_invoice"))
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="QAS Stripe Checkout could not be closed", message=f"Inquiry: {inquiry}")
			frappe.db.commit()
	if result in ("booked", "review"):
		_close_repeat_checkouts(inquiry)
	return result


def _close_repeat_checkouts(inquiry):
	"""A parent who submitted the same class twice must not be able to pay twice."""
	paid = frappe.db.get_value("Inquiry", inquiry, [
		"student", "campus", "preferred_course", "current_appointment_date", "current_appointment_time",
	], as_dict=True)
	if not paid.current_appointment_date or not paid.current_appointment_time:
		return
	for name in frappe.get_all("Inquiry", filters={
		**paid, "campus": paid.campus or "", "name": ["!=", inquiry], "inquiry_type": "Trial Lesson", "payment_pending": 1,
	}, pluck="name"):
		try:
			# Wait for a Checkout that is being opened, so that it is closed as well.
			with frappe.cache.lock(f"qas-trial-checkout:{name}", timeout=180, blocking_timeout=20):
				frappe.db.rollback()
				expire_open_checkouts(frappe.db.get_value("Inquiry", name, "trial_invoice"))
				frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.clear_messages()
			frappe.log_error(title="QAS repeated trial Checkout could not be closed", message=f"Inquiry: {name}\n{frappe.get_traceback()}")
			frappe.db.commit()


def _complete_paid_inquiry(inquiry, book):
	from qas_custom.services.inquiry import _send_needs_review_alert

	doc = frappe.get_doc("Inquiry", inquiry, for_update=True)
	if not cint(doc.get("payment_pending")):
		return "done"
	if not _paid_in_full(doc.get("trial_invoice")):
		return "unpaid"
	paid = {"payment_pending": 0, "payment_completed_at": now_datetime()}
	if doc.get("course_session") or doc.status not in (AWAITING, NEEDS_REVIEW):
		frappe.db.set_value("Inquiry", inquiry, paid)
		if doc.status in ("Cancelled", "Inactive"):
			_send_needs_review_alert(doc, _("Payment was received after this booking was closed."))
		return "flagged"

	doc.update(paid)
	session, reason = _place_for(doc) if book else (None, _("The system could not book the class automatically."))
	if session:
		doc.course_session = session
		doc.review_reason = None
		doc.status = "Booked"
		doc.save(ignore_permissions=True)
		return "booked"
	doc.status = NEEDS_REVIEW
	doc.review_reason = _("Paid – class time to be confirmed (已付款，待确认时间). {0}").format(reason or "").strip()
	doc.save(ignore_permissions=True)
	_send_needs_review_alert(doc, doc.review_reason)
	frappe.enqueue(
		"qas_custom.services.trial_checkout.send_time_to_confirm_email", queue="short", timeout=300,
		enqueue_after_commit=True, job_id=f"qas-trial-time-{inquiry}", deduplicate=True, inquiry=inquiry,
	)
	return "review"


def _paid_in_full(invoice):
	if not invoice or cint(frappe.db.get_value("Sales Invoice", invoice, "docstatus")) != 1:
		return False
	return get_invoice_payable_amount(frappe.get_doc("Sales Invoice", invoice)) <= 0.005


def _place_for(doc):
	"""Lock and check the wanted class. Returns (course_session, None) or (None, reason)."""
	from qas_custom.modules.course_schedule import session_resources as resources
	from qas_custom.services.class_attendance import get_student_session_attendance_entry
	from qas_custom.services.inquiry import _map_trial_form_session

	name = doc.get("requested_course_session")
	if not name:
		# The class may have been scheduled after the form was submitted.
		match = _map_trial_form_session({
			"submitted_form_name": doc.get("submitted_form_name"), "campus": doc.get("campus"),
			"submitted_class_session": doc.get("submitted_class_session"),
			"submitted_trial_date": doc.get("submitted_trial_date"), "preferred_course": doc.get("preferred_course"),
		})
		name = match.get("course_session")
		if not name:
			return None, match.get("reason")
	if not frappe.db.exists("Course Sessions", name):
		return None, _("The requested class no longer exists.")
	frappe.db.sql("select name from `tabStudent` where name=%s for update", doc.student)
	session, slot = resources.session_context(name, lock=True)
	if session.status == "Cancelled":
		return None, _("The requested class was cancelled.")
	if class_has_passed(session.session_date, slot.get("start_time")):
		return None, _("The requested class has already started.")
	existing = get_student_session_attendance_entry(doc.student, name)
	if existing and existing.get("status") != "Cancelled":
		return None, _("This student is already listed for the requested class.")
	enrolled = {row.student for row in frappe.db.sql(
		"""select student from `tabEnrollment` where weekly_timeslot=%s and status in ('Planned', 'Active')
		and enrollment_type='Full-Term' for update""", slot.name, as_dict=True)}
	if doc.student in enrolled:
		return None, _("This student is already enrolled in the requested class.")
	capacity = resources.effective_capacity(slot)
	taken = enrolled | {row.student for row in resources.active_rows(name, lock=True)}
	if capacity > 0 and len(taken) >= capacity:
		return None, _("The requested class is full.")
	return name, None


def recover_paid_inquiries():
	"""Finish bookings whose background job was lost."""
	rows = frappe.db.sql(
		"""select i.name from `tabInquiry` i join `tabSales Invoice` s on s.name = i.trial_invoice
		where i.payment_pending = 1 and s.docstatus = 1 and s.outstanding_amount <= 0.005 limit 50"""
	)
	for (name,) in rows:
		try:
			complete_paid_inquiry(name)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="QAS paid trial recovery failed", message=f"Inquiry: {name}\n{frappe.get_traceback()}")
			frappe.db.commit()
	return len(rows)


# --- Closing an unpaid booking ---------------------------------------------

def expire_open_checkouts(invoice):
	from qas_custom.services import stripe_trial_payments as payments

	if not invoice:
		return
	config = payments.settings()
	for row in frappe.get_all(
		"QAS Stripe Payment", filters={"invoice": invoice, "status": "Open"},
		fields=["name", "checkout_session", "mode"], limit_page_length=0,
	):
		if not config or row.mode != config.mode or not row.checkout_session:
			continue
		session = payments.stripe_request(config, "GET", "checkout/sessions/" + row.checkout_session)
		if session.get("payment_status") == "paid" or session.get("status") == "complete":
			frappe.throw(_("Stripe has already received this payment. Please refresh in a few minutes."))
		if session.get("status") == "open":
			payments.stripe_request(config, "POST", f"checkout/sessions/{row.checkout_session}/expire")
		frappe.db.set_value("QAS Stripe Payment", row.name, "status", "Expired")


def close_unpaid_booking(inquiry_doc, actor=None):
	"""Stop further payment and cancel the invoice without emailing the family."""
	from qas_custom.services.inquiry import _cancel_linked_trial_invoice_for_cancelled_inquiry

	invoice = inquiry_doc.get("trial_invoice")
	if (not cint(frappe.db.get_value("Inquiry", inquiry_doc.name, "payment_pending", for_update=True))
		or _paid_in_full(invoice)):
		frappe.throw(_("Payment has already been received. Please refresh this booking."))
	if invoice and frappe.db.exists("QAS Stripe Payment", {
		"invoice": invoice, "status": ["in", STRIPE_PAID + STRIPE_UNRESOLVED],
	}):
		frappe.throw(_("Stripe received a payment for this booking that needs review first."))
	try:
		expire_open_checkouts(invoice)
	except RuntimeError:
		frappe.throw(_("Stripe could not be reached to close the payment page. Please try again."))
	return _cancel_linked_trial_invoice_for_cancelled_inquiry(inquiry_doc, actor=actor, send_notifications=False)


# --- Staff actions ---------------------------------------------------------

def _payable_inquiry(inquiry):
	if not inquiry:
		frappe.throw(_("Inquiry is required."))
	doc = frappe.get_doc("Inquiry", inquiry)
	reason = payment_block_reason(doc)
	if reason:
		frappe.throw(reason)
	return doc


def _linkable_inquiry(inquiry):
	doc = _payable_inquiry(inquiry)
	if not trial_forms.pay_first_route(doc.get("external_form_id")):
		frappe.throw(_("Online payment is turned off for this website form."))
	return doc


def payment_link(inquiry):
	return {"url": link_url(_linkable_inquiry(inquiry).name), "valid_days": LINK_DAYS}


def email_payment_link(inquiry, actor=None):
	from qas_custom.services.inquiry import add_inquiry_note_core

	doc = _linkable_inquiry(inquiry)
	result = _send(doc, "trial_payment_link", *_payment_email(doc))
	if isinstance(result, dict) and result.get("skipped"):
		frappe.throw(result.get("reason") or _("The payment email could not be sent."))
	return add_inquiry_note_core(doc.name, _("Payment link emailed to the parent."), actor=actor)


def prepare_manual_payment(inquiry):
	"""Give staff an issued invoice to mark as paid (cash, EFTPOS or transfer)."""
	doc = _payable_inquiry(inquiry)
	state, _attempt = _stripe_state(doc.get("trial_invoice"))
	if state != "none":
		frappe.throw(_("Stripe has already received a payment for this booking. Do not take another payment."))
	invoice = ensure_invoice(doc.name)
	if not invoice:
		frappe.throw(_("The Trial Invoice was cancelled or is still a draft. Review it before recording payment."))
	amount = get_invoice_payable_amount(frappe.get_doc("Sales Invoice", invoice))
	if amount <= 0.005:
		complete_paid_inquiry(doc.name)
	return {"invoice": invoice, "amount": amount}


# --- Parent emails ---------------------------------------------------------

def _send(doc, action, subject, message):
	from qas_custom.modules.billing.invoice_settings import get_invoice_settings
	from qas_custom.modules.notifications.commands import _trial_class_reminder_recipient
	from qas_custom.utils.environment import sendmail_or_skip

	email = (_trial_class_reminder_recipient(doc).get("email") or "").strip()
	if not email:
		frappe.throw(_("No parent email address was found for this booking."))
	return sendmail_or_skip(
		action=action, recipients=[email], subject=subject, message=message,
		reference_doctype="Inquiry", reference_name=doc.name,
		reply_to=get_invoice_settings().get("school_email"), delayed=False,
	)


def class_time_text(date, start_time):
	if not date:
		return ""
	text = formatdate(date, "EEEE d MMMM")
	return f"{text} at {format_time(start_time, 'h:mm a').lower()}" if start_time else text


def _message(doc, paragraphs):
	first_name = (str(doc.get("contact_name") or "").split() or ["there"])[0]
	lines = [f"Hi {escape_html(first_name)},", *paragraphs, "Queensland Art School"]
	body = "".join(f'<p style="margin:0 0 18px;font-size:16px;line-height:1.5;">{line}</p>' for line in lines)
	return f'<div style="max-width:600px;margin:0 auto;padding:24px;font-family:Arial,sans-serif;color:#172033;">{body}</div>'


def _payment_email(doc):
	when = class_time_text(doc.get("current_appointment_date"), doc.get("current_appointment_time"))
	booking = f"You started booking {escape_html(doc.get('preferred_course') or 'your first class')}"
	if when:
		booking += f" on {escape_html(when)}"
	if doc.get("campus"):
		booking += f" at our {escape_html(doc.campus)} studio"
	button = (
		f'<a href="{escape_html(link_url(doc.name))}" style="display:inline-block;padding:12px 22px;border-radius:8px;'
		'background:#172033;color:#ffffff;text-decoration:none;font-weight:700;">Complete your booking</a>'
	)
	return "Finish booking your first class at Queensland Art School", _message(doc, [
		booking + ", but the payment wasn’t completed, so the place isn’t held yet.", button, POLICY_TEXT,
		f"Questions? Call {SCHOOL_PHONE} or reply to this email.",
	])


def send_time_to_confirm_email(inquiry):
	doc = frappe.get_doc("Inquiry", inquiry)
	if doc.status != NEEDS_REVIEW or doc.get("course_session") or not doc.get("payment_completed_at"):
		return {"sent": False, "skipped": True}
	return _send_once(doc, "trial_payment_received", "We’ve received your payment – Queensland Art School", _message(doc, [
		f"Thank you. We’ve received your payment for {escape_html(doc.get('preferred_course') or 'your first class')}.",
		"We’ll be in touch shortly to confirm your class time.", POLICY_TEXT,
		f"Questions? Call {SCHOOL_PHONE} or reply to this email.",
	]))


def _event_key(kind, inquiry):
	return f"{kind}:{hashlib.sha256(str(inquiry).encode()).hexdigest()[:24]}"


def _send_once(doc, kind, subject, message):
	"""Record the email before sending, so a retry can never send it twice."""
	from qas_custom.modules.notifications import trial_parent_notifications as notices
	from qas_custom.modules.notifications.commands import _trial_class_reminder_recipient

	try:
		log = notices._reserve_notification_event(
			_event_key(kind, doc.name), _trial_class_reminder_recipient(doc), subject, message, doc.name
		)
	except frappe.DuplicateEntryError:
		return {"sent": False, "skipped": True}
	if not log:
		return {"sent": False, "skipped": True}
	frappe.db.commit()
	try:
		result = _send(doc, kind, subject, message)
	except Exception:
		frappe.log_error(title="QAS trial payment email failed", message=f"Inquiry: {doc.name}\n{frappe.get_traceback()}")
		notices._mark_notification_failed(log, "Email send failed.")
		return {"sent": False}
	if isinstance(result, dict) and result.get("skipped"):
		notices._mark_notification_failed(log, result.get("reason"))
		return {"sent": False, "skipped": True}
	notices._mark_notification_sent(log)
	return {"sent": True}


def run_payment_reminders():
	"""One reminder, 30 to 45 minutes after an unpaid submission."""
	from qas_custom.utils.environment import outbound_email_enabled

	config = trial_forms.settings()
	if not config or not cint(config.reminder_enabled) or not config.reminder_enabled_at or not outbound_email_enabled():
		return {"skipped": True}
	now = now_datetime()
	earliest = max(get_datetime(config.reminder_enabled_at), add_to_date(now, hours=-REMINDER_MAX_AGE_HOURS))
	result = {"sent": 0, "skipped": 0, "failed": 0}
	for name in frappe.get_all("Inquiry", filters=[
		["status", "=", AWAITING], ["payment_pending", "=", 1], ["creation", ">=", earliest],
		["creation", "<=", now - timedelta(minutes=REMINDER_AFTER_MINUTES)],
	], pluck="name", order_by="creation asc", limit_page_length=100):
		try:
			result["sent" if send_payment_reminder(name).get("sent") else "skipped"] += 1
			frappe.db.commit()
		except Exception:
			# Nothing was reserved or sent, so the next run tries again.
			frappe.db.rollback()
			result["failed"] += 1
			frappe.log_error(title="QAS trial payment reminder failed", message=f"Inquiry: {name}\n{frappe.get_traceback()}")
			frappe.db.commit()
	return result


def _replaced_by_another_submission(doc):
	"""The parent submitted again later, or has paid for another request since."""
	return bool(frappe.db.sql(
		"""select name from `tabInquiry` where name != %(name)s and student = %(student)s
		and inquiry_type = 'Trial Lesson' and status not in ('Cancelled', 'Inactive')
		and ((payment_pending = 1 and creation > %(creation)s) or payment_completed_at >= %(creation)s) limit 1""",
		{"name": doc.name, "student": doc.get("student"), "creation": doc.creation},
	))


def send_payment_reminder(inquiry):
	from qas_custom.modules.notifications.trial_parent_notifications import _notification_event_exists

	skipped = {"sent": False, "skipped": True}
	if _notification_event_exists(_event_key("trial_payment_reminder", inquiry)):
		return skipped
	doc = frappe.get_doc("Inquiry", inquiry)
	if (doc.status != AWAITING or not trial_forms.pay_first_route(doc.get("external_form_id"))
		or payment_block_reason(doc) or _paid_in_full(doc.get("trial_invoice"))
		or _replaced_by_another_submission(doc)
		or _stripe_state(doc.get("trial_invoice"))[0] != "none"):
		return skipped
	return _send_once(doc, "trial_payment_reminder", *_payment_email(doc))


def run_scheduled():
	from qas_custom.utils.environment import run_scheduled_or_skip

	run_scheduled_or_skip("trial_payment_recovery", recover_paid_inquiries)
	run_scheduled_or_skip("trial_payment_reminders", run_payment_reminders)
