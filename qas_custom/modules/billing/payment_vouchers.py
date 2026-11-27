from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from secrets import choice
from uuid import UUID
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import cint, now_datetime, nowdate

from qas_custom.modules.billing import store_credit
from qas_custom.modules.billing.commands import run_invoice_mutation_as_administrator
from qas_custom.services.support_view import reject_support_view_write
from qas_custom.utils.environment import payment_block_reason, payment_mutations_enabled


VOUCHER = "QAS Payment Voucher"
ADMIN_ROLES = {"School Admin", "System Manager"}
BRISBANE = ZoneInfo("Australia/Brisbane")
CODE_DIGITS = "23456789"
CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"
CODE_ALPHABET = CODE_DIGITS + CODE_LETTERS
CODE_LENGTH = 8
LEGACY_HEX = "0123456789ABCDEF"
STATUSES = {"Available", "Used", "Voided"}
QUERY_STATUSES = STATUSES | {"Expired"}
SUMMARY_FIELDS = ["code", "applied_cents", "redeemed_at", "reversed_at", "expiry_date", "note"]
HISTORY_FIELDS = SUMMARY_FIELDS + [
	"face_cents", "status", "creation", "issued_by", "voided_by", "voided_at",
	"invoice", "customer", "campuses", "redeemed_by", "outstanding_cents", "forfeited_cents",
	"grant_ledger", "application_ledger", "funding_journal", "application_journal",
	"reversed_by", "grant_reversal", "application_reversal",
]


def _roles():
	reject_support_view_write()
	return set(frappe.get_roles(frappe.session.user)) if frappe.session.user != "Guest" else set()


def _require_school_admin():
	if not ADMIN_ROLES.intersection(_roles()):
		frappe.throw(_("School Admin access is required."), frappe.PermissionError)


def _brisbane_today():
	return datetime.now(BRISBANE).date()


def _face_cents(value):
	try:
		amount = Decimal(str(value))
		if amount.is_finite() and 0 < amount <= Decimal("21474836.47"):
			scaled = amount * 100
			if scaled == scaled.to_integral_value():
				return int(scaled)
	except InvalidOperation:
		pass
	frappe.throw(_("Enter a positive AUD amount with up to two decimal places."))


def _cents(value):
	return int((Decimal(str(value or 0)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _code(value):
	return str(value or "").strip().upper()


def _generate_code():
	while True:
		candidate = "".join(choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
		if any(char in CODE_DIGITS for char in candidate) and any(char in CODE_LETTERS for char in candidate):
			return candidate


def _valid_code(code):
	if len(code) == CODE_LENGTH:
		return all(char in CODE_ALPHABET for char in code)
	if len(code) == 20:
		return all(char in LEGACY_HEX for char in code)
	return False


def _expiry_date(value):
	text = str(value or "").strip()
	if not text:
		frappe.throw(_("Select an expiry date."))
	try:
		parsed = date.fromisoformat(text)
	except ValueError:
		frappe.throw(_("Enter a valid expiry date (YYYY-MM-DD)."))
	if parsed < _brisbane_today():
		frappe.throw(_("Expiry date must be today or later."))
	return parsed.isoformat()


def _note(value):
	text = " ".join(str(value or "").split())
	if len(text) > 200:
		frappe.throw(_("Activity note must be 200 characters or fewer."))
	return text


def _is_expired(voucher, today=None):
	raw = voucher.get("expiry_date") if hasattr(voucher, "get") else getattr(voucher, "expiry_date", None)
	if not raw:
		return False
	if isinstance(raw, datetime):
		exp = raw.date()
	elif isinstance(raw, date):
		exp = raw
	else:
		exp = date.fromisoformat(str(raw)[:10])
	return exp < (today or _brisbane_today())


def issue(face_amount, expiry_date=None, note=None):
	_require_school_admin()
	face_cents = _face_cents(face_amount)
	valid_until = _expiry_date(expiry_date)
	activity_note = _note(note)
	duplicate_error = getattr(frappe, "DuplicateEntryError", ())
	for _attempt in range(20):
		code = _generate_code()
		if frappe.db.exists(VOUCHER, code):
			continue
		voucher = frappe.get_doc({
			"doctype": VOUCHER,
			"code": code,
			"face_cents": face_cents,
			"status": "Available",
			"expiry_date": valid_until,
			"note": activity_note,
			"issued_by": frappe.session.user,
		})
		voucher.request_key = "issued-" + voucher.code
		try:
			voucher.insert(ignore_permissions=True)
		except duplicate_error:
			continue
		return voucher.as_dict()
	frappe.throw(_("Could not generate a unique voucher code. Please try again."))


def history(code=None, status=None, start=0, query=None):
	_require_school_admin()
	today = _brisbane_today()
	conditions = []
	params = {"today": today.isoformat(), "start": max(0, cint(start))}
	if status:
		if status not in QUERY_STATUSES:
			frappe.throw(_("Unknown voucher status."))
		if status == "Available":
			conditions.append("`status` = 'Available' AND (`expiry_date` IS NULL OR `expiry_date` >= %(today)s)")
		elif status == "Expired":
			conditions.append("`status` = 'Available' AND `expiry_date` IS NOT NULL AND `expiry_date` < %(today)s")
		else:
			conditions.append("`status` = %(status)s")
			params["status"] = status
	search = str(query if query is not None else (code or "")).strip()
	if search:
		escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
		params["like"] = f"%{escaped}%"
		params["like_upper"] = f"%{escaped.upper()}%"
		conditions.append(
			"(`code` LIKE %(like_upper)s OR COALESCE(`note`, '') LIKE %(like)s OR COALESCE(`invoice`, '') LIKE %(like_upper)s)"
		)
	where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
	fields_sql = ", ".join(f"`{field}`" for field in HISTORY_FIELDS)
	rows = frappe.db.sql(
		f"SELECT {fields_sql} FROM `tab{VOUCHER}` {where_clause} ORDER BY `creation` DESC, `name` DESC LIMIT %(start)s, 51",
		params,
		as_dict=True,
	)
	items = []
	for row in rows[:50]:
		entry = dict(row)
		if entry.get("expiry_date") is not None:
			entry["expiry_date"] = str(entry["expiry_date"])[:10]
		if entry.get("status") == "Available" and _is_expired(entry, today):
			entry["status"] = "Expired"
		items.append(entry)
	return {"items": items, "has_more": len(rows) > 50}


def _get_voucher(code, lock=False):
	code = _code(code)
	if not _valid_code(code):
		frappe.throw(_("Voucher code is invalid."))
	try:
		return frappe.get_doc(VOUCHER, code, for_update=lock)
	except frappe.DoesNotExistError:
		frappe.throw(_("Voucher code was not found."))


def void(code):
	_require_school_admin()
	voucher = _get_voucher(code, lock=True)
	if voucher.status == "Voided":
		return voucher.as_dict()
	if voucher.status != "Available":
		frappe.throw(_("Only an unused voucher can be voided."))
	voucher.update({"status": "Voided", "voided_by": frappe.session.user, "voided_at": now_datetime()})
	voucher.save(ignore_permissions=True)
	return voucher.as_dict()


def _trial_campuses(invoice):
	filters = {"trial_invoice": invoice.name, "inquiry_type": "Trial Lesson"}
	campuses = frappe.get_all("Inquiry", filters=filters, pluck="campus")
	if not campuses and invoice.get("source_doctype") == "Inquiry" and invoice.get("source_document"):
		inquiry = frappe.db.get_value(
			"Inquiry", invoice.source_document, ["inquiry_type", "trial_invoice", "campus"], as_dict=True,
		)
		if inquiry and inquiry.inquiry_type == "Trial Lesson" and not inquiry.trial_invoice:
			return [inquiry.campus]
	return campuses


def _course_campuses(invoice, rows=None):
	campuses = set()
	if rows is None:
		items = invoice.get("items", [])
		rows = [
			item for item in items
			if item.get("qas_line_type") in store_credit.COURSE_LINE_TYPES
			or any(item.get(field) for field in ("enrollment", "course_session", "course"))
		] or items
	for item in rows:
		enrollment = item.get("enrollment") or (invoice.get("enrollment") if len(rows) == 1 else None)
		timeslots = set()
		if enrollment:
			timeslots.add(frappe.db.get_value("Enrollment", enrollment, "weekly_timeslot"))
		if item.get("course_session"):
			timeslots.add(frappe.db.get_value("Course Sessions", item.course_session, "weekly_timeslot"))
		item_campuses = {
			frappe.db.get_value("Weekly Timeslot", timeslot, "campus") for timeslot in timeslots if timeslot
		}
		if not item_campuses or not all(item_campuses):
			return set()
		campuses.update(item_campuses)
	return campuses


def voucher_scope(invoice):
	"""Return eligibility and the documented campus scope, which can be unknown."""
	if invoice.get("is_return") or invoice.get("qas_stripe_test") or invoice.get("currency") != "AUD":
		return False, set()
	if invoice.get("qas_invoice_type") == "Store Credit Top-up":
		return False, set()
	from qas_custom.services.order_invoices import is_order_invoice

	if is_order_invoice(invoice):
		return False, set()
	trials = _trial_campuses(invoice)
	if trials or invoice.get("source_type") in {"Trial Inquiry", "Replacement Trial Inquiry"}:
		campuses = set(trials) if all(trials) else set()
		enrolled_rows = [item for item in invoice.get("items", []) if item.get("enrollment")]
		if campuses and enrolled_rows:
			course_campuses = _course_campuses(invoice, enrolled_rows)
			campuses = campuses | course_campuses if course_campuses else set()
		return True, campuses
	if store_credit._is_course_invoice(invoice):
		return True, _course_campuses(invoice)
	return False, set()


def invoice_fields(invoice, allowed_campuses=None):
	if not frappe.db.exists("DocType", VOUCHER):
		return {"can_apply_voucher": False, "payment_vouchers": []}
	eligible, campuses = voucher_scope(invoice)
	campus_access = allowed_campuses is None or bool(campuses and campuses <= set(allowed_campuses))
	vouchers = (
		frappe.get_all(VOUCHER, filters={"invoice": invoice.name, "status": "Used"}, fields=SUMMARY_FIELDS)
		if campus_access else []
	)
	active_voucher = any(not row.get("reversed_at") for row in vouchers)
	return {
		"can_apply_voucher": (
			campus_access and eligible and cint(invoice.docstatus) == 1
			and _cents(invoice.get("outstanding_amount")) > 0
			and not active_voucher
		),
		"payment_vouchers": vouchers,
	}


def _authorized_invoice(name, lock=False):
	roles = _roles()
	school_admin = bool(roles & ADMIN_ROLES)
	if not school_admin and "Campus Admin" not in roles:
		frappe.throw(_("Invoice voucher access is required."), frappe.PermissionError)

	# Establish scope before taking a write lock, then check it again on the locked invoice.
	invoice = frappe.get_doc("Sales Invoice", name)
	eligible, campuses = voucher_scope(invoice)
	allowed = None
	if not school_admin:
		from qas_custom.services.campus_admin import _require_campus_admin_profile

		allowed = set(_require_campus_admin_profile()["campuses"])
		if not campuses or not campuses <= allowed:
			frappe.throw(_("This invoice is outside your assigned campuses."), frappe.PermissionError)
	if lock:
		invoice = frappe.get_doc("Sales Invoice", name, for_update=True)
		eligible, campuses = voucher_scope(invoice)
		if allowed is not None and (not campuses or not campuses <= allowed):
			frappe.throw(_("This invoice is outside your assigned campuses."), frappe.PermissionError)
	return invoice, eligible, campuses


def _preview(invoice, eligible, voucher, *, locked=False):
	if not eligible or cint(invoice.docstatus) != 1:
		frappe.throw(_("Vouchers require a submitted AUD course or trial invoice."))
	if voucher.status != "Available":
		frappe.throw(_("This voucher is {0}.").format(_(voucher.status.lower())))
	if _is_expired(voucher):
		frappe.throw(_("This voucher expired on {0}.").format(str(voucher.get("expiry_date"))[:10]))
	outstanding = _cents(invoice.get("outstanding_amount"))
	if outstanding <= 0:
		frappe.throw(_("This invoice has no outstanding amount."))
	if has_live_voucher(invoice.name, lock=locked):
		frappe.throw(_("Only one payment voucher can be applied per invoice."))
	applied = min(voucher.face_cents, outstanding)
	return {
		"invoice": invoice.name, "code": voucher.code, "face_cents": voucher.face_cents,
		"outstanding_cents": outstanding, "applied_cents": applied,
		"remaining_cents": outstanding - applied, "forfeited_cents": voucher.face_cents - applied,
		"expiry_date": str(voucher.get("expiry_date"))[:10] if voucher.get("expiry_date") else None,
		"note": voucher.get("note") or "",
	}


def details(invoice):
	doc, _eligible, _campuses = _authorized_invoice(invoice)
	return invoice_fields(doc)


def preview(invoice, code):
	doc, eligible, _campuses = _authorized_invoice(invoice)
	return _preview(doc, eligible, _get_voucher(code))


def redeem(invoice, code, outstanding_cents, request_key):
	if not payment_mutations_enabled():
		frappe.throw(_(payment_block_reason()))
	try:
		key = str(UUID(str(request_key)))
	except ValueError:
		frappe.throw(_("A valid confirmation ID is required."))
	doc, eligible, campuses = _authorized_invoice(invoice, lock=True)
	voucher = _get_voucher(code, lock=True)
	actor = frappe.session.user
	if voucher.request_key == key:
		if (
			voucher.invoice == doc.name and voucher.redeemed_by == actor
			and voucher.outstanding_cents == cint(outstanding_cents)
		):
			return _result(doc.name, voucher)
		frappe.throw(_("This confirmation ID was used for a different request."))
	if frappe.db.get_value(VOUCHER, {"request_key": key}, "name"):
		frappe.throw(_("This confirmation ID was used for a different request."))

	quote = _preview(doc, eligible, voucher, locked=True)
	if quote["outstanding_cents"] != cint(outstanding_cents):
		return {"changed": True, "preview": quote}
	amount = quote["applied_cents"] / 100
	funding_journal = _post_funding(doc, amount, voucher.code)
	grant = _ledger(doc, voucher, "Voucher Grant", credit=amount, journal=funding_journal)
	application = _ledger(doc, voucher, "Voucher Application", debit=amount)
	application_journal = store_credit.ensure_store_credit_journal_entry(doc, amount, ledger=application.name, posting_date=nowdate())
	frappe.db.set_value(store_credit.LEDGER_DOCTYPE, application.name, "journal_entry", application_journal)
	voucher.update({
		"status": "Used", "invoice": doc.name, "customer": doc.customer,
		"campuses": ", ".join(sorted(campuses)), "redeemed_by": actor, "redeemed_at": now_datetime(),
		"outstanding_cents": quote["outstanding_cents"], "applied_cents": quote["applied_cents"],
		"forfeited_cents": quote["forfeited_cents"], "request_key": key,
		"grant_ledger": grant.name, "application_ledger": application.name,
		"funding_journal": funding_journal, "application_journal": application_journal,
	})
	voucher.save(ignore_permissions=True)
	result = _result(doc.name, voucher)
	if result["remaining_cents"] != quote["remaining_cents"]:
		frappe.throw(_("ERPNext did not apply the expected voucher amount. Please retry."))
	store_credit.sync_invoice_store_credit_snapshot(doc.name, locked=True)
	return result


def _result(invoice, voucher):
	outstanding = frappe.db.get_value("Sales Invoice", invoice, "outstanding_amount", for_update=True)
	return {
		"invoice": invoice, "code": voucher.code, "applied_cents": voucher.applied_cents,
		"forfeited_cents": voucher.forfeited_cents, "remaining_cents": _cents(outstanding),
		"reversed_at": voucher.reversed_at,
		"expiry_date": str(voucher.get("expiry_date"))[:10] if voucher.get("expiry_date") else None,
		"note": voucher.get("note") or "",
	}


def _ledger(invoice, voucher, transaction_type, *, credit=0, debit=0, journal=None):
	return store_credit.create_store_credit_entry(
		customer=invoice.customer, parent=invoice.get("parent"), invoice=invoice.name,
		transaction_type=transaction_type, credit_amount=credit, debit_amount=debit, journal_entry=journal,
		source_doctype=VOUCHER, source_document=voucher.name,
		reason=_("Payment Voucher {0}").format(voucher.code),
	)


def _post_funding(invoice, amount, code):
	funding = frappe.db.get_single_value(store_credit.SETTINGS_DOCTYPE, "payment_voucher_funding_account")
	liability = store_credit.get_store_credit_liability_account(invoice.company)
	account = (
		frappe.db.get_value("Account", funding, ["company", "is_group", "account_currency", "account_type"], as_dict=True)
		if funding else None
	)
	if (
		not account or account.company != invoice.company or account.is_group or account.account_currency != "AUD"
		or account.account_type in {"Cash", "Bank", "Receivable", "Payable"} or not liability or funding == liability
		or frappe.db.get_value("Company", invoice.company, "default_currency") != "AUD"
		or any(frappe.db.get_value("Account", name, "account_currency") != "AUD" for name in (liability, invoice.debit_to))
	):
		frappe.throw(_("Finance must configure an AUD Payment Voucher Funding Account and Store Credit Liability for this company."))

	def post():
		journal = frappe.get_doc({
			"doctype": "Journal Entry", "voucher_type": "Journal Entry", "company": invoice.company,
			"posting_date": nowdate(), "user_remark": _("Payment Voucher {0} funding").format(code),
			"accounts": [
				{
					"account": funding, "debit_in_account_currency": amount,
					"cost_center": invoice.get("cost_center")
					or frappe.db.get_value("Company", invoice.company, "cost_center"),
				},
				{"account": liability, "credit_in_account_currency": amount},
			],
		})
		journal.flags.ignore_permissions = True
		journal.insert(ignore_permissions=True)
		journal.submit()
		return journal.name

	return run_invoice_mutation_as_administrator(post)


def reverse_invoice_vouchers(invoice, method=None):
	"""Reverse the earmarked grant and application together as part of invoice cancellation."""
	if not frappe.db.exists("DocType", VOUCHER):
		return 0
	actor = frappe.session.user
	frappe.db.get_value("Sales Invoice", invoice.name, "name", for_update=True)
	vouchers = frappe.db.get_values(
		VOUCHER, {"invoice": invoice.name, "status": "Used", "reversed_at": ["is", "not set"]},
		"name", pluck=True, order_by="name", for_update=True,
	)
	reversed_cents = 0
	for name in vouchers:
		voucher = frappe.get_doc(VOUCHER, name, for_update=True)
		amount = voucher.applied_cents / 100
		application = _ledger(invoice, voucher, "Voucher Reversal", credit=amount, journal=voucher.application_journal)
		grant = _ledger(invoice, voucher, "Voucher Reversal", debit=amount, journal=voucher.funding_journal)
		for journal_name in (voucher.application_journal, voucher.funding_journal):
			def cancel():
				journal = frappe.get_doc("Journal Entry", journal_name)
				journal.flags.ignore_permissions = True
				journal.flags.payment_voucher_reversal = True
				journal.cancel()

			run_invoice_mutation_as_administrator(cancel)
		voucher.update({
			"application_reversal": application.name, "grant_reversal": grant.name,
			"reversed_at": now_datetime(), "reversed_by": actor,
		})
		voucher.save(ignore_permissions=True)
		reversed_cents += voucher.applied_cents
	if reversed_cents:
		store_credit.sync_invoice_store_credit_snapshot(invoice.name, locked=True)
	return reversed_cents / 100


def guard_voucher_journal_cancel(journal, method=None):
	if journal.flags.get("payment_voucher_reversal") or not frappe.db.exists("DocType", VOUCHER):
		return
	if frappe.db.exists(VOUCHER, {"application_journal": journal.name}) or frappe.db.exists(
		VOUCHER, {"funding_journal": journal.name},
	):
		frappe.throw(_("Cancel the invoice to reverse its payment voucher."))


def lock_payment_invoice_references(payment, method=None):
	allocations = {}
	for row in payment.get("references", []):
		if row.reference_doctype == "Sales Invoice" and row.reference_name:
			name = row.reference_name
			allocations[name] = allocations.get(name, 0) + _cents(row.allocated_amount)
	_lock_invoice_allocations(payment, allocations, method)


def lock_journal_invoice_references(journal, method=None):
	if journal.flags.get("payment_voucher_reversal"):
		return
	allocations = {}
	for row in journal.get("accounts", []):
		if row.reference_type == "Sales Invoice" and row.reference_name and row.party_type == "Customer":
			name = row.reference_name
			amount = _cents(row.credit_in_account_currency) - _cents(row.debit_in_account_currency)
			allocations[name] = allocations.get(name, 0) + amount
	_lock_invoice_allocations(journal, allocations, method)


def _lock_invoice_allocations(document, allocations, method):
	expected = {}
	for name, allocated in sorted(allocations.items()):
		invoice = frappe.db.get_value(
			"Sales Invoice", name, ["docstatus", "outstanding_amount", "currency", "is_return"],
			as_dict=True, for_update=True,
		)
		if not invoice or invoice.currency != "AUD" or invoice.is_return or allocated <= 0:
			continue
		outstanding = _cents(invoice.outstanding_amount)
		if method == "before_submit" and (cint(invoice.docstatus) != 1 or allocated > max(0, outstanding)):
			frappe.throw(_("Invoice {0} changed. Refresh the outstanding amount before posting payment.").format(name))
		if cint(invoice.docstatus) == 1 and has_live_voucher(name):
			expected[name] = outstanding + allocated if method == "before_cancel" else outstanding - allocated
	document.flags.voucher_expected_outstanding = expected


def has_live_voucher(invoice, *, lock=True):
	return bool(frappe.db.exists("DocType", VOUCHER) and frappe.db.get_value(
		VOUCHER, {"invoice": invoice, "status": "Used", "reversed_at": ["is", "not set"]}, "name", for_update=lock,
	))


def verify_invoice_allocations(document, method=None):
	# ERPNext can read an older ledger snapshot while waiting for the invoice lock.
	for name, expected in (document.flags.get("voucher_expected_outstanding") or {}).items():
		current = frappe.db.get_value("Sales Invoice", name, "outstanding_amount", for_update=True)
		if _cents(current) != expected:
			frappe.throw(_("Invoice {0} changed while posting payment. Retry with the latest balance.").format(name))


def on_invoice_cancel(invoice, method=None):
	reverse_invoice_vouchers(invoice)
