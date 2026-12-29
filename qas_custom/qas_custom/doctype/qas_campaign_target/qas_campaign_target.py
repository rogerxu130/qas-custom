from hashlib import sha256

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, escape_html, get_link_to_form, nowdate

from qas_custom.services.campaigns import (
    CAMPAIGN,
    CAMPAIGN_EMAIL,
    IN_FLIGHT,
    SNAPSHOT_FIELDS,
    STEPS,
    TARGET,
    Roster,
    _student_rows,
    require_open,
    require_recipient,
)

STATUS_DATES = {
    "Sent": "sent_date",
    "Responded": "responded_date",
    "Incentive ready": "incentive_ready_date",
    "Incentive delivered": "incentive_delivered_date",
}


class QASCampaignTarget(Document):
    def _save(self, *args, **kwargs):
        if not self.is_new() and self.name:
            # Frappe locks the target in check_if_latest. Lock its campaign first
            # so form edits and bulk operations use the same lock order.
            campaign = frappe.db.get_value(TARGET, self.name, "campaign")
            if campaign:
                frappe.db.get_value(CAMPAIGN, campaign, "name", for_update=True)
        return super()._save(*args, **kwargs)

    def validate(self):
        if not self.campaign:
            frappe.throw(_("Select a campaign."))
        campaign = frappe.get_doc(CAMPAIGN, self.campaign, for_update=True)
        if not self.flags.campaign_delivery:
            require_open(campaign)
        previous = self.get_doc_before_save()
        if previous:
            if self.campaign != previous.campaign or self.student != previous.student:
                frappe.throw(_("The campaign and student cannot be changed."))
            for field in (*SNAPSHOT_FIELDS, "target_key", "parent_record", "latest_comment", "has_comment",
                          "incentive_delivered_by"):
                self.set(field, previous.get(field))
            if not self.flags.campaign_delivery:
                self.last_email = previous.last_email
                self.sent_template = previous.sent_template
        else:
            self.set_initial_snapshot(campaign)
            self.latest_comment = None
            self.has_comment = 0
            self.incentive_delivered_by = None
            self.last_email = None
            self.sent_template = None

        self.validate_status(campaign, previous)
        self.status_label = campaign.action_label if self.status == "Responded" else self.status

    def set_initial_snapshot(self, campaign):
        snapshot = {}
        if campaign.target_unit == "Student":
            if not self.student:
                frappe.throw(_("Select a student for this campaign."))
            student = self.flags.campaign_student or _student_rows([self.student]).get(self.student)
            if not student:
                frappe.throw(_("Student was not found."))
            self.parent_record = student.guardian
            snapshot = self.flags.campaign_snapshot
            if snapshot is None:
                snapshot, _courses = Roster().snapshot(self.student)
            snapshot = {**snapshot, "student_name": student.student_name}
            identity_field = "student"
        else:
            if self.student:
                frappe.throw(_("Family campaign targets must use a parent record."))
            identity_field = "parent_record"

        parent = require_recipient(
            self.parent_record, self.flags.campaign_recipients, check_unsubscribe=False,
        )
        snapshot["parent_name"] = parent["parent_name"]
        for field in SNAPSHOT_FIELDS:
            self.set(field, snapshot.get(field, 0 if field == "is_current" else None))

        identity = self.get(identity_field)
        filters = {"campaign": self.campaign, identity_field: identity}
        if frappe.db.get_value(TARGET, filters, "name", for_update=True):
            frappe.throw(_("This target is already in the campaign."))
        key = f"{self.campaign}|{campaign.target_unit}|{identity}"
        self.target_key = sha256(key.encode()).hexdigest()

    def validate_status(self, campaign, previous):
        if self.status in STEPS[3:] and not cint(campaign.has_incentive):
            link = get_link_to_form(CAMPAIGN, campaign.name, escape_html(campaign.name))
            frappe.throw(_(
                "This campaign has no incentive. Open the campaign {0}, tick Has Incentive, "
                "fill in Incentive Description and save. Then change this status again."
            ).format(link))
        old_status = previous.status if previous else "Not sent"
        if self.status == old_status or self.status not in STEPS:
            return
        if self.status == "Sent" and not self.flags.campaign_delivery:
            require_recipient(self.parent_record, self.flags.campaign_recipients)

        new_index = STEPS.index(self.status)
        # A declined or ineligible target keeps its dates. If it re-enters the
        # workflow, those dates show which later steps must be cleared.
        if old_status in STEPS:
            backwards = STEPS.index(old_status) > new_index
        else:
            backwards = any(previous.get(STATUS_DATES[step]) for step in STEPS[new_index + 1:])
        if backwards:
            for step in STEPS[new_index + 1:]:
                self.set(STATUS_DATES[step], None)
            if self.status == "Not sent":
                self.reminder_date = None
            self.incentive_delivered_by = None

        date_field = STATUS_DATES.get(self.status)
        if date_field and not self.get(date_field):
            self.set(date_field, nowdate())
        if self.status == "Incentive delivered":
            self.incentive_delivered_by = frappe.session.user

    def on_trash(self):
        require_open(frappe.get_doc(CAMPAIGN, self.campaign, for_update=True))
        if self.last_email and frappe.db.get_value(CAMPAIGN_EMAIL, self.last_email, "status") in IN_FLIGHT:
            frappe.throw(_("A target with a campaign email in progress cannot be deleted."))
        if self.status != "Not sent":
            frappe.throw(_("Only Not sent targets can be deleted. Use Declined or Not eligible for other targets."))
