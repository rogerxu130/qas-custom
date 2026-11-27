import frappe

from qas_custom.modules.billing import payment_vouchers


@frappe.whitelist(methods=["POST"])
def issue(face_amount, expiry_date=None, note=None):
	return payment_vouchers.issue(face_amount, expiry_date=expiry_date, note=note)


@frappe.whitelist(methods=["POST"])
def void(code):
	return payment_vouchers.void(code)


@frappe.whitelist(methods=["GET"])
def history(code=None, status=None, start=0, query=None):
	return payment_vouchers.history(code=code, status=status, start=start, query=query)


@frappe.whitelist(methods=["POST"])
def preview(invoice, code):
	return payment_vouchers.preview(invoice, code)


@frappe.whitelist(methods=["POST"])
def redeem(invoice, code, outstanding_cents, request_key):
	return payment_vouchers.redeem(invoice, code, outstanding_cents, request_key)


@frappe.whitelist(methods=["GET"])
def details(invoice):
	return payment_vouchers.details(invoice)
