"""Website trial forms that take payment before a class place is booked.

Form 5 never appears here: it keeps its original flow, even when these settings
are missing or broken.
"""
from __future__ import annotations

import re
import time
from hashlib import sha256
from hmac import compare_digest

import frappe
from frappe.utils import cint

SETTINGS = "QAS Trial Form Settings"
MIN_PAY_KEY_LENGTH = 16
_META_COOKIE = re.compile(r"fb\.[0-9]\.[0-9]{10,16}\.[A-Za-z0-9_.\-]{1,1000}")


def settings():
	if not frappe.db.exists("DocType", SETTINGS):
		return None
	return frappe.get_single(SETTINGS)


def pay_first_route(form_id):
	"""The enabled route for a website form, or None."""
	form_id = str(form_id or "").strip()
	config = settings() if form_id else None
	return next(
		(row for row in (config.get("routes") or []) if cint(row.enabled) and str(row.form_id) == form_id), None
	) if config else None


def pay_key_hash(pay_key):
	pay_key = pay_key.strip() if isinstance(pay_key, str) else ""
	return sha256(pay_key.encode()).hexdigest() if MIN_PAY_KEY_LENGTH <= len(pay_key) <= 200 else ""


def pay_key_matches(pay_key, stored_hash):
	supplied = pay_key_hash(pay_key)
	return bool(supplied and stored_hash and compare_digest(supplied, stored_hash))


def pay_first_fields(payload):
	"""Values kept outside the raw webhook payload, which staff can read."""
	fbclid = payload.get("fbclid")
	fbc = _meta_cookie(payload.get("fbc"))
	if not fbc and isinstance(fbclid, str) and re.fullmatch(r"[A-Za-z0-9_.\-]{1,1000}", fbclid.strip()):
		fbc = f"fb.1.{int(time.time() * 1000)}.{fbclid.strip()}"
	return {
		"pay_key_hash": pay_key_hash(payload.get("pay_key")),
		"meta_fbp": _meta_cookie(payload.get("fbp"))[:255],
		"meta_fbc": fbc,
	}


def _meta_cookie(value):
	value = value.strip() if isinstance(value, str) else ""
	return value if _META_COOKIE.fullmatch(value) else ""


def is_pay_first(inquiry_doc):
	return bool(cint(inquiry_doc.get("payment_pending")) or inquiry_doc.get("payment_completed_at"))


def awaiting_first_payment(inquiry_doc):
	"""Unpaid pay-first booking that staff have not booked into a class themselves."""
	return bool(cint(inquiry_doc.get("payment_pending")) and not inquiry_doc.get("course_session"))


def unbooked_pay_first_invoices():
	"""Invoices of pay-first bookings that were never paid or booked.

	The family gets one payment reminder instead of overdue-invoice emails.
	"""
	if not frappe.db.has_column("Inquiry", "payment_pending"):
		return []
	return frappe.get_all("Inquiry", filters={
		"payment_pending": 1, "course_session": ["is", "not set"], "trial_invoice": ["is", "set"],
	}, pluck="trial_invoice", limit_page_length=0)
