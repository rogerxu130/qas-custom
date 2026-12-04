"""Reverse an erroneous manual receipt while keeping its invoice open."""

import frappe
from frappe import _
from frappe.utils import cint, escape_html, flt, strip_html

from qas_custom.modules.billing.store_credit import (
	get_store_credit_bonus_for_source,
	sync_invoice_store_credit_snapshot,
)
from qas_custom.services.school_admin import _require_school_admin
from qas_custom.utils.environment import payment_block_reason, payment_mutations_enabled


@frappe.whitelist(methods=["GET"])
def preview(invoice=None):
	_require_school_admin()
	doc = _submitted_invoice(invoice)
	payment_names = frappe.get_all(
		"Payment Entry Reference",
		filters={
			"parenttype": "Payment Entry",
			"reference_doctype": "Sales Invoice",
			"reference_name": doc.name,
		},
		pluck="parent",
		distinct=True,
	)
	audit_comments = _payment_comments(doc.name)
	payments = []
	for name in payment_names:
		payment = frappe.get_doc("Payment Entry", name)
		if _blocked_reason(doc, payment, audit_comments):
			continue
		payments.append({
			"name": payment.name,
			"amount": payment.references[0].allocated_amount,
			"date": payment.posting_date,
			"method": payment.mode_of_payment,
			"reference": payment.reference_no,
		})
	return {**_invoice_summary(doc), "payments": sorted(payments, key=lambda row: (str(row["date"]), row["name"]), reverse=True)}


@frappe.whitelist(methods=["POST"])
def reverse(invoice=None, payment_entry=None, reason=None):
	_require_school_admin()
	if not payment_mutations_enabled():
		frappe.throw(_(payment_block_reason()))
	reason = str(reason or "").strip()
	if not reason or not payment_entry:
		frappe.throw(_("Select the payment and enter a reason."))
	doc = _submitted_invoice(invoice, lock=True)
	payment = frappe.get_doc("Payment Entry", payment_entry, for_update=True)
	if blocked_reason := _blocked_reason(doc, payment, _payment_comments(doc.name)):
		frappe.throw(blocked_reason)

	payment.flags.ignore_permissions = True
	payment.cancel()
	doc.reload()
	sync_invoice_store_credit_snapshot(doc, locked=True)
	doc.add_comment(
		"Info",
		_("Reversed erroneous School Admin payment {0}. Reason: {1}").format(
			escape_html(payment.name), escape_html(reason)
		),
	)
	return {**_invoice_summary(doc), "payment_entry": payment.name}


def _submitted_invoice(invoice, *, lock=False):
	name = str(invoice or "").strip()
	if not name:
		frappe.throw(_("Enter the invoice number."))
	doc = frappe.get_doc("Sales Invoice", name, for_update=lock)
	if cint(doc.docstatus) != 1 or cint(doc.is_return):
		frappe.throw(_("Select a submitted sales invoice."))
	return doc


def _invoice_summary(doc):
	return {
		"invoice": doc.name,
		"customer": doc.customer_name or doc.customer,
		"currency": doc.currency,
		"outstanding_amount": doc.outstanding_amount,
	}


def _payment_comments(invoice):
	comments = frappe.get_all(
		"Comment",
		filters={"reference_doctype": "Sales Invoice", "reference_name": invoice, "comment_type": "Info"},
		pluck="content",
	)
	return {strip_html(comment or "").strip() for comment in comments}


def _blocked_reason(invoice, payment, audit_comments):
	if cint(payment.docstatus) != 1:
		return _("This payment is no longer submitted. Check the invoice again.")
	if (
		payment.payment_type != "Receive"
		or payment.party_type != "Customer"
		or payment.party != invoice.customer
		or "stripe" in str(payment.mode_of_payment or "").lower()
		or str(payment.reference_no or "").startswith(("pi_", "ch_", "cs_"))
		or len(payment.references) != 1
		or flt(payment.unallocated_amount) != 0
	):
		return _("This payment requires manual review in Frappe.")
	reference = payment.references[0]
	if (
		reference.reference_doctype != "Sales Invoice"
		or reference.reference_name != invoice.name
		or flt(reference.allocated_amount) <= 0
	):
		return _("This payment is not allocated solely to the selected invoice.")
	provenance = "Payment recorded by School Admin: {0}."
	if not {template.format(payment.name) for template in (provenance, _(provenance))} & audit_comments:
		return _("Only payments recorded using School Admin can be reversed here.")
	if get_store_credit_bonus_for_source("Payment Entry", payment.name):
		return _("This payment granted a Store Credit bonus and requires manual review in Frappe.")
	return None
