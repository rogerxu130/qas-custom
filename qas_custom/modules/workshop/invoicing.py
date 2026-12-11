"""Write Workshop Enrollments and engine-priced discounts onto a Draft Sales Invoice.

Shared by website registration and the School Admin "Create Draft Invoice"
action. Never commits: callers own the transaction.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt, getdate

from qas_custom.modules.billing.commands import (
	get_invoice_customer,
	run_invoice_mutation_as_administrator,
	sync_invoice_student_summary,
)
from qas_custom.modules.billing.drafts import new_invoice_draft
from qas_custom.modules.billing.invoice_settings import apply_invoice_payment_snapshot
from qas_custom.modules.common import has_field, set_if_field
from qas_custom.modules.notifications.guard import disable_sales_invoice_auto_notifications
from qas_custom.modules.workshop.pricing import price_workshop_batch
from qas_custom.services.display_labels import get_student_display_code, get_student_parent_name


INVOICE_ADJUSTMENT_FIELD = "qas_is_invoice_adjustment"


def format_session_dates(dates) -> str:
	"""Parent-facing date text: 'Mon 11 Jan 2027' or 'Mon 11 – Fri 15 Jan 2027'."""
	dates = sorted(getdate(value) for value in dates or [] if value)
	if not dates:
		return ""

	def full(value):
		return f"{value:%a} {value.day} {value:%b %Y}"

	first, last = dates[0], dates[-1]
	if first == last:
		return full(first)
	if (first.year, first.month) == (last.year, last.month):
		return f"{first:%a} {first.day} – {full(last)}"
	if first.year == last.year:
		return f"{first:%a} {first.day} {first:%b} – {full(last)}"
	return f"{full(first)} – {full(last)}"


def active_session_dates(offerings):
	rows = frappe.get_all(
		"Workshop Session",
		filters={"workshop_offering": ["in", list(offerings) or [""]], "status": ["!=", "Cancelled"]},
		fields=["workshop_offering", "session_date"],
		order_by="session_date asc",
		limit_page_length=0,
	)
	result = {}
	for row in rows:
		result.setdefault(row.workshop_offering, []).append(row.session_date)
	return result


def load_active_bundles(offerings):
	"""Active Workshop Bundle Discounts that contain any of ``offerings``."""
	offerings = list(set(offerings))
	if not offerings:
		return []
	parents = frappe.get_all(
		"Workshop Bundle Discount Offering",
		filters={"parenttype": "Workshop Bundle Discount", "workshop_offering": ["in", offerings]},
		pluck="parent",
		limit_page_length=0,
	)
	if not parents:
		return []
	bundles = frappe.get_all(
		"Workshop Bundle Discount",
		filters={"name": ["in", list(set(parents))], "status": "Active"},
		fields=[
			"name", "title", "minimum_count", "discount_type", "discount_value",
			"combine_with_early_bird", "invoice_description",
		],
		order_by="name asc",
		limit_page_length=0,
	)
	if not bundles:
		return []
	members = frappe.get_all(
		"Workshop Bundle Discount Offering",
		filters={"parenttype": "Workshop Bundle Discount", "parent": ["in", [b.name for b in bundles]]},
		fields=["parent", "workshop_offering"],
		order_by="idx asc",
		limit_page_length=0,
	)
	by_parent = {}
	for row in members:
		by_parent.setdefault(row.parent, []).append(row.workshop_offering)
	return [dict(bundle, offerings=by_parent.get(bundle.name, [])) for bundle in bundles]


def build_pricing_lines(enrollments):
	"""Plain pricing input for the engine; one line per Workshop Enrollment."""
	offering_names = list({row.workshop_offering for row in enrollments})
	offerings = {
		row.name: row
		for row in frappe.get_all(
			"Workshop Offering",
			filters={"name": ["in", offering_names or [""]]},
			fields=["name", "title", "early_bird_price", "early_bird_deadline"],
			limit_page_length=0,
		)
	}
	dates = active_session_dates(offering_names)
	lines = []
	for enrollment in enrollments:
		offering = offerings.get(enrollment.workshop_offering) or frappe._dict()
		lines.append({
			"key": enrollment.name,
			"offering": enrollment.workshop_offering,
			"title": offering.get("title") or enrollment.workshop_offering,
			"label": format_session_dates(dates.get(enrollment.workshop_offering)),
			"standard_price": flt(enrollment.standard_price_snapshot),
			"early_bird_price": flt(offering.get("early_bird_price")),
			"early_bird_deadline": offering.get("early_bird_deadline"),
			"pricing_date": enrollment.enrollment_date,
		})
	return lines, dates


def price_enrollments(enrollments):
	lines, dates = build_pricing_lines(enrollments)
	return price_workshop_batch(lines, load_active_bundles([line["offering"] for line in lines])), lines, dates


def invoice_workshop_enrollments(enrollments, *, pricing_source):
	"""Add ``enrollments`` (Active, one family, not yet invoiced) to the family's
	Workshop Draft and append engine discounts. Returns invoice, pricing and
	whether a new Draft was created. Does not commit."""
	from qas_custom.services.workshops import (
		_find_draft_workshop_invoice,
		_invoice_has_workshop_enrollment_item,
		_workshop_invoice_item,
	)

	enrollments = list(enrollments)
	if not enrollments:
		frappe.throw(_("Select at least one Workshop Enrollment to invoice."))
	parents = {row.parent for row in enrollments}
	if len(parents) != 1:
		frappe.throw(_("Workshop Enrollments on one invoice must belong to the same Parent / Family."))
	for row in enrollments:
		if row.status != "Active":
			frappe.throw(_("Activate Workshop Enrollment {0} before creating an invoice.").format(row.name))
		if row.get("invoice"):
			frappe.throw(_("Workshop Enrollment {0} already has an invoice: {1}.").format(row.name, row.invoice))

	parent = parents.pop()
	customer = get_invoice_customer(parent)
	item_code = _workshop_invoice_item()
	pricing, lines, dates = price_enrollments(enrollments)
	line_by_key = {line["key"]: line for line in lines}

	disable_sales_invoice_auto_notifications()
	invoice_name = _find_draft_workshop_invoice(parent=parent, customer=customer)
	created = not bool(invoice_name)
	invoice = (
		new_invoice_draft(customer=customer, parent=parent, invoice_type="Workshop")
		if created else frappe.get_doc("Sales Invoice", invoice_name)
	)
	if created:
		set_if_field(invoice, "source_doctype", "Workshop Enrollment")
		set_if_field(invoice, "source_document", enrollments[0].name)
		set_if_field(invoice, "primary_student", enrollments[0].student)
		set_if_field(invoice, "billing_note", _("Draft Workshop invoice. Review and apply any manual discount before submitting."))

	offering_campus = {
		row.name: row.campus
		for row in frappe.get_all(
			"Workshop Offering",
			filters={"name": ["in", list(line_by_key[key]["offering"] for key in line_by_key)]},
			fields=["name", "campus"],
		)
	}
	for enrollment in enrollments:
		if _invoice_has_workshop_enrollment_item(invoice, enrollment.name):
			frappe.throw(_("Workshop Enrollment {0} is already on invoice {1}.").format(enrollment.name, invoice.name))
		line = line_by_key[enrollment.name]
		append_workshop_item(
			invoice,
			enrollment,
			title=line["title"],
			campus=offering_campus.get(enrollment.workshop_offering),
			date_label=line["label"],
			item_code=item_code,
		)

	if pricing["adjustments"]:
		append_invoice_adjustments(invoice, pricing["adjustments"])
		_append_billing_note(invoice, pricing, pricing_source)

	sync_invoice_student_summary(invoice)
	apply_invoice_payment_snapshot(invoice)
	if created:
		run_invoice_mutation_as_administrator(lambda: invoice.insert(ignore_permissions=True))
	else:
		run_invoice_mutation_as_administrator(lambda: invoice.save(ignore_permissions=True))
	if flt(invoice.get("grand_total")) < 0:
		frappe.throw(_("Invoice total cannot be negative."))

	for enrollment in enrollments:
		enrollment.invoice = invoice.name
		enrollment.invoice_status = "Draft"
		enrollment.invoice_amount = invoice.grand_total
		enrollment.save(ignore_permissions=True)
	return {"invoice": invoice, "pricing": pricing, "created": created}


def append_workshop_item(invoice, enrollment, *, title, campus, date_label, item_code):
	student_name = get_student_parent_name(enrollment.student) or enrollment.student
	description = "\n".join(value for value in (title, student_name, campus, date_label) if value)
	item = invoice.append("items", {
		"item_code": item_code,
		"item_name": title,
		"description": description,
		"qty": 1,
		"rate": flt(enrollment.standard_price_snapshot),
	})
	set_if_field(item, "qas_line_type", "Workshop")
	set_if_field(item, "student", enrollment.student)
	set_if_field(item, "student_display_name", student_name)
	set_if_field(item, "student_code", get_student_display_code(enrollment.student) or enrollment.student)
	set_if_field(item, "enrollment", enrollment.name)
	return item


def append_invoice_adjustments(invoice, adjustments):
	"""Append ordinary, editable QAS Adjustments (same shape as the Draft Invoice
	Editor's Add Adjustment / Apply discount template). Existing rows are kept."""
	from qas_custom.services.school_admin import (
		_invoice_adjustment_rows,
		_resolve_invoice_adjustment_account,
		_resolve_invoice_adjustment_cost_center,
	)

	if not has_field("Sales Taxes and Charges", INVOICE_ADJUSTMENT_FIELD):
		frappe.throw(_("Invoice adjustments are not available until the latest site migration has completed."))
	# Item income accounts and the company are only filled in by ERPNext's
	# missing-value pass; resolve them first so the adjustment uses the item account.
	invoice.run_method("set_missing_values")
	existing_rows = _invoice_adjustment_rows(invoice)
	account_head = _resolve_invoice_adjustment_account(invoice, existing_rows=existing_rows)
	cost_center = _resolve_invoice_adjustment_cost_center(invoice, existing_rows=existing_rows)
	for adjustment in adjustments:
		amount = flt(adjustment.get("amount"))
		if not amount:
			continue
		values = {
			"charge_type": "Actual",
			"account_head": account_head,
			"description": adjustment["description"],
			"tax_amount": amount,
			"included_in_print_rate": 0,
		}
		if cost_center:
			values["cost_center"] = cost_center
		row = invoice.append("taxes", values)
		set_if_field(row, INVOICE_ADJUSTMENT_FIELD, 1)


def _append_billing_note(invoice, pricing, pricing_source):
	parts = []
	for adjustment in pricing["adjustments"]:
		source = adjustment.get("source") or {}
		if source.get("type") == "bundle":
			parts.append(_("Bundle {0} ({1}): {2}").format(source.get("bundle"), source.get("bundle_title") or "", adjustment["amount"]))
		elif source.get("type") == "early_bird":
			parts.append(_("Early bird {0}: {1}").format(source.get("offering"), adjustment["amount"]))
	if not parts:
		return
	line = _("Workshop pricing ({0}): {1}").format(pricing_source, "; ".join(parts))
	current = (invoice.get("billing_note") or "").strip()
	set_if_field(invoice, "billing_note", f"{current}\n{line}".strip())


def uninvoiced_active_enrollments_for_student(enrollment):
	"""Admin path batch: every Active, not-yet-invoiced Workshop Enrollment of the
	same student and family, so manual registration prices like the website."""
	names = frappe.get_all(
		"Workshop Enrollment",
		filters={"student": enrollment.student, "parent": enrollment.parent, "status": "Active"},
		fields=["name", "invoice"],
		order_by="creation asc",
		limit_page_length=0,
	)
	result = []
	for row in names:
		if row.invoice:
			continue
		if frappe.db.get_value(
			"Sales Invoice",
			{"source_doctype": "Workshop Enrollment", "source_document": row.name, "docstatus": ["<", 2]},
			"name",
		):
			continue
		result.append(frappe.get_doc("Workshop Enrollment", row.name))
	if not any(row.name == enrollment.name for row in result):
		result.append(enrollment)
	return result
