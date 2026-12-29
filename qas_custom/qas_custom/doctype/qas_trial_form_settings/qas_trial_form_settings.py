import re
from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, now_datetime


class QASTrialFormSettings(Document):
	def validate(self):
		self._validate_routes()
		self._validate_meta()
		before = self.get_doc_before_save()
		if cint(self.reminder_enabled):
			if not self.reminder_enabled_at or not before or not cint(before.reminder_enabled):
				self.reminder_enabled_at = now_datetime()
		else:
			self.reminder_enabled_at = None

	def _validate_routes(self):
		from qas_custom.services.inquiry import TRIAL_FORM_ID

		seen = set()
		for row in self.routes:
			row.form_id = str(row.form_id or "").strip()
			if not re.fullmatch(r"[1-9][0-9]{0,8}", row.form_id):
				frappe.throw(_("Row {0}: enter the numeric Fluent Forms ID.").format(row.idx))
			if row.form_id == TRIAL_FORM_ID:
				frappe.throw(_("Form {0} keeps its existing booking flow and cannot be listed here.").format(TRIAL_FORM_ID))
			if row.form_id in seen:
				frappe.throw(_("Form {0} is listed more than once.").format(row.form_id))
			seen.add(row.form_id)
			for fieldname in ("success_url", "cancel_url"):
				url = str(row.get(fieldname) or "").strip()
				row.set(fieldname, url)
				parts = urlsplit(url)
				if (url or cint(row.enabled)) and (parts.scheme != "https" or not parts.hostname or parts.fragment):
					frappe.throw(_("Row {0}: both return pages must be full https addresses.").format(row.idx))

	def _validate_meta(self):
		self.meta_pixel_id = str(self.meta_pixel_id or "").strip()
		self.meta_test_event_code = str(self.meta_test_event_code or "").strip()
		if not cint(self.meta_enabled):
			return
		if not re.fullmatch(r"[0-9]{5,20}", self.meta_pixel_id):
			frappe.throw(_("Enter the numeric Meta Pixel ID."))
		if not self.get_password("meta_access_token", raise_exception=False):
			frappe.throw(_("Enter the Meta access token before turning on Purchase events."))
