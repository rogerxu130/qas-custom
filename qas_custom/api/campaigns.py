"""Role-checked Desk endpoints for QAS Campaign."""

import frappe
from frappe.rate_limiter import rate_limit

from qas_custom.services import campaign_emails, campaigns


@frappe.whitelist(methods=["GET", "POST"])
def overview(campaign=None):
    campaigns.require_admin()
    return campaigns.overview(campaign)


@frappe.whitelist(methods=["GET", "POST"])
def roster_options(campaign=None):
    campaigns.require_admin()
    return campaigns.roster_options(campaigns.campaign_doc(campaign))


@frappe.whitelist(methods=["GET", "POST"])
def preview_import(campaign=None, terms=None, campuses=None, courses=None, only_current=0):
    campaigns.require_admin()
    return campaigns.preview_import(
        campaigns.campaign_doc(campaign), terms=terms, campuses=campuses, courses=courses,
        only_current=only_current,
    )


@frappe.whitelist(methods=["POST"])
def import_students(campaign=None, terms=None, campuses=None, courses=None, only_current=0):
    campaigns.require_admin()
    return campaigns.import_students(
        campaigns.campaign_doc(campaign, lock=True, permission="write"),
        terms=terms, campuses=campuses, courses=courses, only_current=only_current,
    )


@frappe.whitelist(methods=["GET", "POST"])
def search_students(campaign=None, text=None):
    campaigns.require_admin()
    return campaigns.search_students(campaigns.campaign_doc(campaign), text)


@frappe.whitelist(methods=["POST"])
def search_parents_by_email(text=None):
    campaigns.require_admin()
    return campaigns.search_parents_by_email(text)


@frappe.whitelist(methods=["POST"])
def add_student(campaign=None, student=None):
    campaigns.require_admin()
    return campaigns.add_student(campaigns.campaign_doc(campaign, lock=True, permission="write"), student)


@frappe.whitelist(methods=["GET", "POST"])
def target_context(target=None):
    campaigns.require_admin()
    return campaigns.target_context(target)


@frappe.whitelist(methods=["GET", "POST"])
def selection_summary(names=None, operation=None):
    campaigns.require_admin()
    return campaigns.selection_summary(names, operation)


@frappe.whitelist(methods=["POST"])
def bulk_update(names=None, operation=None, batch=None, status=None, include_siblings=1,
                sent_date=None, sent_note=None, update_already_sent=0):
    campaigns.require_admin()
    return campaigns.bulk_update(names, operation, batch, status, include_siblings,
                                 sent_date, sent_note, update_already_sent)


@frappe.whitelist(methods=["GET", "POST"])
def batch_options(campaign=None):
    campaigns.require_admin()
    return campaigns.batch_options(campaigns.campaign_doc(campaign))


@frappe.whitelist(methods=["POST"])
def preview_export(names=None, campaign=None, batch=None, campus=None, include_siblings=1):
    campaigns.require_admin()
    return campaigns.export_data(
        names=names, campaign=campaign, batch=batch, campus=campus, include_siblings=include_siblings,
    )[0]


@frappe.whitelist(methods=["POST"])
def export_xlsx(names=None, campaign=None, batch=None, campus=None, include_siblings=1):
    campaigns.require_admin()
    return campaigns.export_xlsx(
        names=names, campaign=campaign, batch=batch, campus=campus, include_siblings=include_siblings,
    )


@frappe.whitelist(methods=["POST"])
def record_response(target=None, confirm_without_screenshots=0):
    campaigns.require_admin()
    files = frappe.request.files.getlist("screenshots") if frappe.request else []
    return campaigns.record_response(target, files, confirm_without_screenshots)


@frappe.whitelist(methods=["GET", "POST"])
def email_options(campaign=None):
    campaigns.require_admin()
    return campaign_emails.desk_options(campaigns.campaign_doc(campaign))


@frappe.whitelist(methods=["POST"])
def select_email_account(campaign=None, account=None):
    campaigns.require_admin()
    return campaign_emails.select_account(campaigns.campaign_doc(campaign, lock=True, permission="write"), account)


@frappe.whitelist(methods=["POST"])
def email_review(campaign=None, batch=None, campus=None, email_type=None, templates=None, resend=0):
    campaigns.require_admin()
    return campaign_emails.review(campaigns.campaign_doc(campaign), batch, campus, email_type, templates, resend)


@frappe.whitelist(methods=["POST"])
def edit_email_rows(campaign=None, selection=None, ids=None, field=None, value=None, student=None):
    campaigns.require_admin()
    return campaign_emails.edit_rows(
        campaigns.campaign_doc(campaign, lock=True, permission="write"), selection, ids, field, value, student,
    )


@frappe.whitelist(methods=["POST"])
def send_test_email(campaign=None, selection=None, email=None, row_id=None):
    campaigns.require_admin()
    return campaign_emails.send_test(
        campaigns.campaign_doc(campaign, permission="write"), selection, email, row_id,
    )


@frappe.whitelist(methods=["POST"])
def send(campaign=None, kind=None, email_type=None, selection=None, templates=None, rows=None, resend=0):
    campaigns.require_admin()
    return campaign_emails.send(
        campaigns.campaign_doc(campaign, lock=True, permission="write"),
        kind, email_type, selection, templates, rows, resend,
    )


@frappe.whitelist(methods=["GET", "POST"])
def email_delivery_status(campaign=None):
    campaigns.require_admin()
    return campaign_emails.delivery_status(campaigns.campaign_doc(campaign))


@frappe.whitelist(methods=["POST"])
def cancel_pending_emails(campaign=None):
    campaigns.require_admin()
    return campaign_emails.cancel_pending(campaigns.campaign_doc(campaign, lock=True, permission="write"))


@frappe.whitelist(methods=["POST"])
def retry_failed_email(campaign=None, name=None):
    campaigns.require_admin()
    return campaign_emails.retry_failed(campaigns.campaign_doc(campaign, lock=True, permission="write"), name)


@frappe.whitelist(methods=["POST"])
def set_family_subscription(target=None, unsubscribe=1):
    campaigns.require_admin()
    doc = frappe.get_doc(campaigns.TARGET, target)
    doc.check_permission("write")
    campaign_emails.set_family_subscription(doc, unsubscribe)


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
@rate_limit(limit=30, seconds=60)
def unsubscribe(token=None, test=None):
    campaign_emails.unsubscribe_request(token, test)
