"""Role-checked Desk endpoints for QAS Campaign."""

import frappe

from qas_custom.services import campaigns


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
