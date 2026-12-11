"""School Admin management of Workshop Bundle Discounts (Workshops → Pricing Rules)."""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint, flt


ADMIN_ROLES = {"School Admin", "System Manager"}
BUNDLE_FIELDS = (
	"name", "title", "status", "minimum_count", "discount_type", "discount_value",
	"combine_with_early_bird", "invoice_description", "modified",
)


def get_school_admin_workshop_bundle_discounts_data(include_inactive=1):
	_require_school_admin()
	filters = {} if cint(include_inactive) else {"status": "Active"}
	rows = frappe.get_all(
		"Workshop Bundle Discount",
		filters=filters,
		fields=list(BUNDLE_FIELDS),
		order_by="status asc, modified desc",
		limit_page_length=500,
	)
	members = _members([row.name for row in rows])
	offerings = _offering_summaries({name for names in members.values() for name in names})
	return {"items": [_bundle_payload(row, members.get(row.name, []), offerings) for row in rows]}


def save_school_admin_workshop_bundle_discount_data(bundle_discount=None, payload=None):
	_require_school_admin()
	payload = _payload(payload)
	doc = (
		frappe.get_doc("Workshop Bundle Discount", bundle_discount)
		if bundle_discount
		else frappe.new_doc("Workshop Bundle Discount")
	)
	for field in ("title", "status", "minimum_count", "discount_type", "discount_value", "invoice_description"):
		if field in payload:
			doc.set(field, payload.get(field))
	if "combine_with_early_bird" in payload:
		doc.combine_with_early_bird = 1 if cint(payload.get("combine_with_early_bird")) else 0
	if "offerings" in payload:
		names = []
		for value in payload.get("offerings") or []:
			name = (value.get("workshop_offering") or value.get("name")) if isinstance(value, dict) else value
			name = str(name or "").strip()
			if name and name not in names:
				names.append(name)
		missing = [name for name in names if not frappe.db.exists("Workshop Offering", name)]
		if missing:
			frappe.throw(_("Workshop Offering not found: {0}").format(", ".join(missing)))
		doc.set("offerings", [{"workshop_offering": name} for name in names])
	if doc.is_new() and not doc.status:
		doc.status = "Active"
	doc.save(ignore_permissions=True)
	frappe.db.commit()
	members = _members([doc.name])
	return {"bundle": _bundle_payload(doc, members.get(doc.name, []), _offering_summaries(members.get(doc.name, [])))}


def active_bundles_for_offering(offering):
	"""Read-only list for the Offering Overview."""
	parents = frappe.get_all(
		"Workshop Bundle Discount Offering",
		filters={"parenttype": "Workshop Bundle Discount", "workshop_offering": offering},
		pluck="parent",
	)
	if not parents:
		return []
	rows = frappe.get_all(
		"Workshop Bundle Discount",
		filters={"name": ["in", list(set(parents))], "status": "Active"},
		fields=list(BUNDLE_FIELDS),
		order_by="title asc",
	)
	members = _members([row.name for row in rows])
	return [
		{
			"name": row.name,
			"title": row.title,
			"discount_label": _discount_label(row),
			"trigger_label": _trigger_label(row, len(members.get(row.name, []))),
			"combine_with_early_bird": cint(row.combine_with_early_bird),
		}
		for row in rows
	]


def _members(names):
	if not names:
		return {}
	rows = frappe.get_all(
		"Workshop Bundle Discount Offering",
		filters={"parenttype": "Workshop Bundle Discount", "parent": ["in", list(names)]},
		fields=["parent", "workshop_offering"],
		order_by="idx asc",
		limit_page_length=0,
	)
	result = {}
	for row in rows:
		result.setdefault(row.parent, []).append(row.workshop_offering)
	return result


def _offering_summaries(names):
	from qas_custom.modules.workshop.invoicing import active_session_dates, format_session_dates

	names = list(names)
	if not names:
		return {}
	rows = frappe.get_all(
		"Workshop Offering",
		filters={"name": ["in", names]},
		fields=["name", "title", "status", "standard_price", "early_bird_price", "early_bird_deadline"],
		limit_page_length=0,
	)
	dates = active_session_dates(names)
	return {
		row.name: {
			"name": row.name,
			"title": row.title,
			"status": row.status,
			"dates": format_session_dates(dates.get(row.name)),
			"standard_price": flt(row.standard_price),
			"early_bird_price": flt(row.early_bird_price) or None,
			"early_bird_deadline": str(row.early_bird_deadline or "") or None,
		}
		for row in rows
	}


def _bundle_payload(row, offering_names, offerings):
	return {
		"name": row.get("name"),
		"title": row.get("title"),
		"status": row.get("status"),
		"offerings": [offerings.get(name) or {"name": name, "title": name, "dates": "", "status": ""} for name in offering_names],
		"minimum_count": cint(row.get("minimum_count")) or None,
		"discount_type": row.get("discount_type"),
		"discount_value": flt(row.get("discount_value")),
		"combine_with_early_bird": cint(row.get("combine_with_early_bird")),
		"invoice_description": row.get("invoice_description"),
		"discount_label": _discount_label(row),
		"trigger_label": _trigger_label(row, len(offering_names)),
		"standard_total": flt(sum(flt((offerings.get(name) or {}).get("standard_price")) for name in offering_names)),
		"modified": str(row.get("modified") or ""),
	}


def _discount_label(row):
	value = flt(row.get("discount_value"))
	if row.get("discount_type") == "Percentage":
		return "{0:g}% off".format(value)
	return "${0:,.2f} off".format(value)


def _trigger_label(row, total):
	minimum = cint(row.get("minimum_count"))
	if not minimum or minimum >= total:
		return "All {0} selected".format(total)
	return "Any {0} of {1}".format(minimum, total)


def _payload(value):
	if value is None:
		value = frappe.form_dict.get("payload")
	if isinstance(value, str):
		return json.loads(value) if value.strip() else {}
	return dict(value or {})


def _require_school_admin():
	if frappe.session.user == "Guest" or not set(frappe.get_roles(frappe.session.user)).intersection(ADMIN_ROLES):
		frappe.throw(_("Only School Admin or System Manager users can manage Workshop pricing rules."), frappe.PermissionError)
