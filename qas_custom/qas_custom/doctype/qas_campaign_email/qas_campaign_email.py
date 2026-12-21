import frappe
from frappe import _
from frappe.model.document import Document


class QASCampaignEmail(Document):
    def validate(self):
        if not self.flags.campaign_delivery:
            frappe.throw(_("Campaign email records are written by the delivery service."), frappe.PermissionError)
