import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, getdate

from qas_custom.services.campaigns import CAMPAIGN_EMAIL, IN_FLIGHT, TARGET, require_open


class QASCampaign(Document):
    def validate(self):
        if self.start_date and self.end_date and getdate(self.end_date) < getdate(self.start_date):
            frappe.throw(_("End date cannot be earlier than start date."))
        if cint(self.has_incentive) and not (self.incentive_description or "").strip():
            frappe.throw(_("Enter an incentive description."))
        previous = self.get_doc_before_save()
        if not previous:
            self.email_account = None
            return
        self.email_account = previous.email_account
        if self.status == "Closed" and previous.status != "Closed" and frappe.db.get_value(
            CAMPAIGN_EMAIL, {"campaign": self.name, "status": ("in", IN_FLIGHT)}, "name", for_update=True,
        ):
            frappe.throw(_("This campaign has emails in progress. Wait for delivery or cancel pending emails."))
        if previous.status == "Closed" and self.status != "Active" and any(
            self.has_value_changed(df.fieldname) for df in self.meta.fields
        ):
            require_open(previous)
        if self.target_unit != previous.target_unit and frappe.db.get_value(
            TARGET, {"campaign": self.name}, "name", for_update=True
        ):
            frappe.throw(_("You cannot change the target unit after adding targets."))
        if cint(previous.has_incentive) and not cint(self.has_incentive) and frappe.db.get_value(
            TARGET, {"campaign": self.name, "status": ("in", ("Incentive ready", "Incentive delivered"))},
            "name", for_update=True,
        ):
            frappe.throw(_("You cannot remove the incentive while targets are in an incentive status."))

    def on_update(self):
        if self.get_doc_before_save() and self.has_value_changed("action_label"):
            targets = frappe.qb.DocType(TARGET)
            (
                frappe.qb.update(targets)
                .set(targets.status_label, self.action_label)
                .where((targets.campaign == self.name) & (targets.status == "Responded"))
            ).run()
