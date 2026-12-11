from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt


class WorkshopBundleDiscount(Document):
	def validate(self):
		self.title = (self.title or "").strip()
		self.invoice_description = (self.invoice_description or "").strip()
		if not self.title:
			frappe.throw(_("Bundle title is required."))
		if not self.invoice_description:
			frappe.throw(_("Parent-facing invoice description is required."))
		if self.status not in {"Active", "Inactive"}:
			frappe.throw(_("Bundle status must be Active or Inactive."))
		if self.discount_type not in {"Fixed Amount", "Percentage"}:
			frappe.throw(_("Discount type must be Fixed Amount or Percentage."))
		if flt(self.discount_value) <= 0:
			frappe.throw(_("Discount value must be greater than zero."))
		if self.discount_type == "Percentage" and flt(self.discount_value) > 100:
			frappe.throw(_("Percentage discount cannot exceed 100%."))
		offerings = [row.workshop_offering for row in (self.offerings or []) if row.workshop_offering]
		if len(offerings) != len(self.offerings or []):
			frappe.throw(_("Every bundle row must select a Workshop Offering."))
		if len(set(offerings)) != len(offerings):
			frappe.throw(_("A Workshop Offering can appear only once in a bundle."))
		if len(offerings) < 2:
			frappe.throw(_("A bundle needs at least two Workshop Offerings."))
		if self.minimum_count in (None, "") or cint(self.minimum_count) == 0:
			self.minimum_count = None
		elif not 2 <= cint(self.minimum_count) <= len(offerings):
			frappe.throw(_("Minimum selected Offerings must be between 2 and {0}.").format(len(offerings)))
