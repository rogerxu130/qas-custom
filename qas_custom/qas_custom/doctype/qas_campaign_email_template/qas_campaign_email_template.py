import frappe
from frappe import _
from frappe.model.document import Document

from qas_custom.services.campaign_email_templates import validate_template


class QASCampaignEmailTemplate(Document):
    def validate(self):
        validate_template(self.subject, self.body)
        # Test metadata is set only by the test-send service.
        previous = self.get_doc_before_save()
        for field in ("tested_hash", "last_tested_on", "last_tested_to"):
            self.set(field, previous.get(field) if previous else None)

    def on_trash(self):
        if frappe.db.exists("QAS Campaign Email", {"template": self.name}):
            frappe.throw(_("A template used by a campaign email cannot be deleted."))
