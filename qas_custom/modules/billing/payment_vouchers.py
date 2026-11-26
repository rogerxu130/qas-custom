from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from secrets import token_hex
from uuid import UUID

import frappe
from frappe import _
from frappe.utils import cint, now_datetime, nowdate

from qas_custom.modules.billing import store_credit
from qas_custom.modules.billing.commands import run_invoice_mutation_as_administrator
from qas_custom.services.support_view import reject_support_view_write
from qas_custom.utils.environment import payment_block_reason, payment_mutations_enabled


VOUCHER = "QAS Payment Voucher"
ADMIN_ROLES = {"School Admin", "System Manager"}
STATUSES = {"Available", "Used", "Voided"}
SUMMARY_FIELDS = ["code", "applied_cents", "redeemed_at", "reversed_at"]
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


def issue(face_amount):
	_require_school_admin()
	voucher = frappe.get_doc({
		"doctype": VOUCHER,
		"code": token_hex(10).upper(),
		"face_cents": _face_cents(face_amount),
		"status": "Available",
		"issued_by": frappe.session.user,
	})
	voucher.request_key = "issued-" + voucher.code
	voucher.insert(ignore_permissions=True)
	return voucher.as_dict()


def history(code=None, status=None, start=0):
	_require_school_admin()
	filters = {}
	if code:
		filters["code"] = _code(code)
	if status:
		if status not in STATUSES:
			frappe.throw(_("Unknown voucher status."))
		filters["status"] = status
	rows = frappe.get_all(
		VOUCHER, filters=filters, fields=HISTORY_FIELDS,
		order_by="creation desc, name desc", start=max(0, cint(start)), limit=51,
	)
	return {"items": rows[:50], "has_more": len(rows) > 50}


def _get_voucher(code, lock=False):
	code = _code(code)
	if len(code) != 20 or any(char not in "0123456789ABCDEF" for char in code):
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
	return {
		"can_apply_voucher": campus_access and eligible and cint(invoice.docstatus) == 1
		and _cents(invoice.get("outstanding_amount")) > 0,
		"payment_vouchers": (
			frappe.get_all(VOUCHER, filters={"invoice": invoice.name, "status": "Used"}, fields=SUMMARY_FIELDS)
			if campus_access else []
		),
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


def _preview(invoice, eligible, voucher):
	if not eligible or cint(invoice.docstatus) != 1:
		frappe.throw(_("Vouchers require a submitted AUD course or trial invoice."))
	if voucher.status != "Available":
		frappe.throw(_("This voucher is {0}.").format(_(voucher.status.lower())))
	outstanding = _cents(invoice.get("outstanding_amount"))
	if outstanding <= 0:
		frappe.throw(_("This invoice has no outstanding amount."))
	applied = min(voucher.face_cents, outstanding)
	return {
		"invoice": invoice.name, "code": voucher.code, "face_cents": voucher.face_cents,
		"outstanding_cents": outstanding, "applied_cents": applied,
		"remaining_cents": outstanding - applied, "forfeited_cents": voucher.face_cents - applied,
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

	quote = _preview(doc, eligible, voucher)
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


def has_live_voucher(invoice):
	return bool(frappe.db.exists("DocType", VOUCHER) and frappe.db.get_value(
		VOUCHER, {"invoice": invoice, "status": "Used", "reversed_at": ["is", "not set"]}, "name", for_update=True,
	))


def verify_invoice_allocations(document, method=None):
	# ERPNext can read an older ledger snapshot while waiting for the invoice lock.
	for name, expected in (document.flags.get("voucher_expected_outstanding") or {}).items():
		current = frappe.db.get_value("Sales Invoice", name, "outstanding_amount", for_update=True)
		if _cents(current) != expected:
			frappe.throw(_("Invoice {0} changed while posting payment. Retry with the latest balance.").format(name))


def on_invoice_cancel(invoice, method=None):
	reverse_invoice_vouchers(invoice)
