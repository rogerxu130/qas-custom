"""Send Purchase events for online trial payments to the Meta Conversions API.

Parameters follow Meta's "Using the API" and "Customer Information Parameters"
pages, read on 2026-12-29. Nothing here may affect the accounting result.
"""
from __future__ import annotations

import json
import re
import time
from hashlib import sha256
from urllib.parse import urlsplit, urlunsplit

import frappe
import requests
from frappe.utils import add_to_date, cint, flt, now_datetime

from qas_custom.services import trial_forms

EVENT = "Meta Conversion Event"
API_VERSION = "v27.0"
RETRY_MINUTES = (15, 15, 30, 60, 180, 360, 720)
MAX_ATTEMPTS = len(RETRY_MINUTES) + 1
MAX_EVENT_AGE = 7 * 86400  # Meta rejects older events.


def capture_stripe_payment(attempt):
	"""Record one event inside the settlement transaction; a worker delivers it."""
	frappe.db.savepoint("meta_conversion")
	try:
		config = trial_forms.settings()
		if not config or not cint(config.meta_enabled):
			return None
		test_code = str(config.meta_test_event_code or "").strip()
		# Simulated money may only ever reach Meta's Test Events view.
		if attempt.mode != "Live" and not test_code:
			return None
		inquiry = frappe.db.get_value(
			"Inquiry", {"trial_invoice": attempt.invoice, "inquiry_type": "Trial Lesson"},
			["name", "external_form_id"], as_dict=True,
		)
		route = trial_forms.pay_first_route(inquiry.external_form_id) if inquiry else None
		if not route or not cint(route.send_to_meta) or frappe.db.exists(EVENT, attempt.name):
			return None
		event = frappe.get_doc({
			"doctype": EVENT, "stripe_payment": attempt.name, "inquiry": inquiry.name, "event_name": "Purchase",
			"status": "Pending", "event_time": int(time.time()), "value": attempt.amount_cents / 100,
			"currency": "AUD", "test_event": cint(bool(test_code)), "next_retry_at": now_datetime(),
		}).insert(ignore_permissions=True)
	except Exception:
		frappe.db.rollback(save_point="meta_conversion")
		frappe.log_error(title="Meta conversion could not be recorded", message=f"Stripe Payment: {attempt.name}\n{frappe.get_traceback()}")
		return None
	try:
		_enqueue(event.name)
	except Exception:
		pass  # The committed record is picked up by the scheduled retry.
	return event.name


def _enqueue(event):
	frappe.enqueue(
		"qas_custom.services.meta_conversions.deliver", queue="short", timeout=120,
		enqueue_after_commit=True, job_id=f"qas-meta-conversion-{event}", deduplicate=True,
		conversion=event,  # enqueue() keeps the name "event" for itself.
	)


def retry_pending():
	config = trial_forms.settings()
	if not config or not cint(config.meta_enabled):
		return 0
	names = frappe.get_all(EVENT, filters={"status": "Pending", "next_retry_at": ["<=", now_datetime()]},
		pluck="name", order_by="next_retry_at asc", limit_page_length=50)
	for name in names:
		deliver(name)
	return len(names)


def run_scheduled():
	from qas_custom.utils.environment import run_scheduled_or_skip

	run_scheduled_or_skip("meta_conversion_retry", retry_pending)


def deliver(conversion):
	lock = frappe.cache.lock(f"qas-meta-conversion:{conversion}", timeout=60, blocking_timeout=0.1)
	if not lock.acquire():
		return "busy"
	try:
		frappe.db.rollback()
		doc = frappe.get_doc(EVENT, conversion)
		config = trial_forms.settings()
		if doc.status != "Pending" or not cint(config.meta_enabled):
			return doc.status
		error = _send(doc, config)
		doc.attempt_count = cint(doc.attempt_count) + 1
		doc.last_error = error or ""
		if not error:
			doc.status, doc.sent_at, doc.next_retry_at = "Sent", now_datetime(), None
		elif doc.attempt_count >= MAX_ATTEMPTS or time.time() - cint(doc.event_time) > MAX_EVENT_AGE:
			doc.status, doc.next_retry_at = "Failed", None
			frappe.log_error(title="Meta conversion failed", message=f"Event: {doc.name}\n{error}")
		else:
			doc.next_retry_at = add_to_date(now_datetime(), minutes=RETRY_MINUTES[doc.attempt_count - 1])
		doc.save(ignore_permissions=True)
		frappe.db.commit()
		return doc.status
	finally:
		try:
			lock.release()
		except Exception:
			pass


def _send(doc, config):
	"""Return a short error without personal data or credentials, or None on success."""
	try:
		inquiry = frappe.get_doc("Inquiry", doc.inquiry)
		form = {
			"data": json.dumps([build_event(doc, inquiry)]),
			# Sent as a form field, never in the URL, which network errors can expose.
			"access_token": config.get_password("meta_access_token"),
		}
		if cint(doc.test_event):
			code = str(config.meta_test_event_code or "").strip()
			if not code:
				return "Test event code was removed before this test event was sent."
			form["test_event_code"] = code
		response = requests.post(
			f"https://graph.facebook.com/{API_VERSION}/{config.meta_pixel_id}/events", data=form, timeout=(5, 20)
		)
	except Exception as exc:
		return f"Request failed: {type(exc).__name__}"
	try:
		body = response.json()
	except ValueError:
		body = {}
	if response.status_code == 200 and not body.get("error"):
		return None
	error = body.get("error") if isinstance(body.get("error"), dict) else {}
	return f"HTTP {response.status_code}, code {error.get('code')}, subcode {error.get('error_subcode')}, trace {error.get('fbtrace_id')}"


def build_event(doc, inquiry):
	user_data = {
		"em": _hashed(str(inquiry.get("contact_email") or "").strip().lower()),
		"ph": _hashed(normalise_phone(inquiry.get("contact_phone"))),
		"client_ip_address": inquiry.get("payment_client_ip"),
		"client_user_agent": inquiry.get("payment_client_user_agent"),
		"fbp": inquiry.get("meta_fbp"),
		"fbc": inquiry.get("meta_fbc"),
	}
	event = {
		"event_name": "Purchase", "event_time": cint(doc.event_time), "event_id": doc.stripe_payment,
		"action_source": "website",
		"user_data": {key: value for key, value in user_data.items() if value},
		"custom_data": {"value": flt(doc.value, 2), "currency": doc.currency or "AUD"},
	}
	if inquiry.get("source_url"):
		# The query string can carry click IDs and form values.
		event["event_source_url"] = urlunsplit(urlsplit(inquiry.source_url)._replace(query="", fragment=""))
	return event


def normalise_phone(phone):
	"""Digits only with the country code; local Australian numbers become 61…"""
	digits = re.sub(r"\D", "", str(phone or ""))
	international = str(phone or "").strip().startswith("+") or digits.startswith("00")
	digits = digits.lstrip("0")
	if not digits:
		return ""
	if not international and len(digits) == 9:
		digits = "61" + digits
	elif digits.startswith("610"):
		digits = "61" + digits[3:]
	return digits


def _hashed(value):
	return [sha256(value.encode()).hexdigest()] if value else None
