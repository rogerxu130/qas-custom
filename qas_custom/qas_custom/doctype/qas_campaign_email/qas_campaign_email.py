import frappe
from frappe import _
from frappe.model.document import Document

from qas_custom.services.campaigns import IN_FLIGHT


class QASCampaignEmail(Document):
    def validate(self):
        if not self.flags.campaign_delivery:
            frappe.throw(_("Campaign email records are written by the delivery service."), frappe.PermissionError)

    def on_trash(self):
        if self.status in IN_FLIGHT:
            frappe.throw(_("A campaign email in progress cannot be deleted."))
