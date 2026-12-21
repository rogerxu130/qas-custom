"""Campaign Desk roster, previews and email delivery."""

import json
import re
from collections import Counter, defaultdict
from email.utils import formataddr
from hashlib import sha256
from html import escape
from smtplib import SMTPAuthenticationError

import frappe
from frappe import _
from frappe.email.doctype.email_queue.email_queue import QueueBuilder, get_email_retry_limit
from frappe.utils import cint, get_url, now_datetime, validate_email_address

from qas_custom.services import campaigns
from qas_custom.services.campaign_email_templates import LETTERS, first_word, join_children, preferred_name, render_template

EMAIL = campaigns.CAMPAIGN_EMAIL
TEMPLATE = "QAS Campaign Email Template"
LANGUAGES = ("English", "Chinese")
EMAIL_TYPES = ("Promotional", "Non-promotional")
UNSUBSCRIBE_PATH = "/api/method/qas_custom.api.campaigns.unsubscribe"
FOOTERS = {
    "English": ("If you'd prefer not to receive emails like this, ", "unsubscribe here", "."),
    "Chinese": ("如果您不想再收到这类邮件，请", "点这里退订", "。"),
}
DEFAULT_SENDER = "Queensland Art School"


def _digest(*values):
    return sha256(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _as_dict(value):
    if isinstance(value, str):
        value = frappe.parse_json(value)
    if not isinstance(value, dict):
        frappe.throw(_("Invalid campaign email selection."))
    return value


def _email_types(campaign):
    if campaign.campaign_type in ("Review", "Referral") or cint(campaign.has_incentive):
        return EMAIL_TYPES[:1]
    return EMAIL_TYPES


def _sending_problem(campaign):
    if campaign.status != "Active":
        return _("The campaign must be Active to send emails.")
    return _mail_problem()


def _mail_problem():
    if cint(frappe.conf.get("campaign_email_disabled")):
        return _("Campaign email sending is disabled on this site.")
    if frappe.are_emails_muted():
        return _("System emails are muted.")
    if cint(frappe.db.get_default("suspend_email_queue")):
        return _("The Email Queue is paused.")
    return ""


def _account(name, *, lock=False):
    if not name:
        frappe.throw(_("Select an outgoing email account."))
    account = frappe.db.get_value(
        "Email Account", name, ["name", "email_id", "enable_outgoing", "always_bcc",
                                "always_use_account_name_as_sender_name"], as_dict=True, for_update=lock,
    )
    if not account or not account.enable_outgoing or not account.email_id:
        frappe.throw(_("The selected outgoing email account is unavailable."))
    if account.always_bcc:
        frappe.throw(_("Select an outgoing account without automatic BCC."))
    return account


def select_account(campaign, name):
    campaigns.require_open(campaign)
    if name:
        _account(name)
    frappe.db.set_value(campaigns.CAMPAIGN, campaign.name, "email_account", name or None)
    return name or ""


def desk_options(campaign):
    targets = campaigns._get_targets({"campaign": campaign.name})
    return {
        "batches": sorted({row.batch for row in targets if row.batch}),
        "campuses": sorted({row.campus for row in targets if row.campus}),
        "templates": frappe.get_list(
            TEMPLATE, filters={"campaign": campaign.name, "kind": "Initial"},
            fields=["name", "title", "language"], order_by="title asc, name asc", limit_page_length=0,
        ),
        "accounts": frappe.get_all(
            "Email Account", filters={"enable_outgoing": 1}, fields=["name", "email_id"], order_by="name asc",
        ),
        "account": campaign.email_account,
        "email_types": _email_types(campaign),
        "test_to": frappe.db.get_value("User", frappe.session.user, "email") or "",
        "problem": _sending_problem(campaign),
    }


def _templates(campaign, selection):
    templates = {}
    for language in LANGUAGES:
        name = selection.get(language)
        if not name:
            continue
        template = frappe.get_doc(TEMPLATE, name)
        template.check_permission("read")
        if (template.campaign, template.kind, template.language) != (campaign.name, "Initial", language):
            frappe.throw(_("Choose an Initial template for this campaign and language."))
        templates[language] = template
    return templates


def _name_details(original, preferred, language):
    original = original or ""
    value = preferred_name(original, preferred)
    warnings = []
    if (len(value) == 1 or re.search(r"[\d()（）]", value) or value.casefold().rstrip(".") in
            {"mr", "mrs", "ms", "miss", "dr"} or (language == "English" and not re.search(f"[{LETTERS}]", value))):
        warnings.append(_("Check the name {0}.").format(original))
    # Do not flag a straightforward first-name extraction or case change.
    if not preferred and value.casefold() != original.strip().casefold() and (
        not original.strip().casefold().startswith(value.casefold() + " ")
        or re.search(r"[\d()（）\u3400-\u9fff]", original)
    ):
        warnings.append(_("Check the default name for {0}.").format(original))
    return {"original": original, "value": value, "warnings": warnings}


def _footer(language, email_type, url):
    if email_type != "Promotional":
        return "", ""
    lead, link, end = FOOTERS[language]
    return (
        f'<p>{lead}<a href="{escape(url or "#", quote=True)}">{link}</a>{end}</p>',
        f"\n\n{lead}{link}{end}" + (f"\n{url}" if url else ""),
    )


def _body_document(markup):
    return ('<!doctype html><html><head><meta charset="utf-8"></head>'
            '<body style="margin:0;padding:16px;font-family:Arial,sans-serif;font-size:16px">'
            f'<div style="max-width:600px;margin:auto">{markup}</div></body></html>')


def _sender_name(campaign, account):
    if account and account.always_use_account_name_as_sender_name:
        return account.name
    return " ".join((campaign.sender_name or "").split()) or DEFAULT_SENDER


def _prepared(campaign, account, template, context, email_type, url=None):
    subject, markup, plain, blanks = render_template(template.subject, template.body, context)
    footer, text_footer = _footer(template.language, email_type, url)
    return {
        "subject": subject, "body_html": _body_document(markup + footer), "body_text": plain + text_footer,
        "sender_name": _sender_name(campaign, account), "sender_email": account.email_id if account else "",
        "blanks": blanks,
    }


def _row(campaign, group, recipients, preferred, review_links, templates, account, email_type, history, footer_url):
    first = group[0]
    parents = sorted({target.parent_record for target in group},
                     key=lambda parent: ((recipients.get(parent)["parent_name"] or "").casefold(), parent or ""))
    parent = next((parent for parent in parents if parent), None)
    email = recipients.email(parent)
    targets = [target for target in group if target.status not in campaigns.EXCLUDED_STATUSES]
    if not targets:
        return None
    language = next((row.email_language for row in group if row.email_language in LANGUAGES), "English")
    greeting = _name_details(recipients.get(parent)["parent_name"], preferred["Parent"].get(parent), language)
    children = [
        {"student": row.student, **_name_details(row.student_name, preferred["Student"].get(row.student), language)}
        for row in targets if row.student
    ]
    child_names = join_children([child["value"] for child in children], language)
    campuses = Counter(row.campus for row in targets if row.campus)
    campus = next((row.email_campus for row in group if row.email_campus in campuses), None)
    warnings = [*greeting["warnings"], *(warning for child in children for warning in child["warnings"])]
    errors = []
    if len(campuses) > 1:
        warnings.append(_("Children attend multiple campuses."))
    if not campus and campuses:
        ranking = campuses.most_common(2)
        if len(ranking) > 1 and ranking[0][1] == ranking[1][1]:
            errors.append(_("Choose a campus."))
        else:
            campus = ranking[0][0]

    for identity in parents:
        reason = recipients.reason(identity, check_unsubscribe=False)
        if reason:
            errors.append(_(campaigns.REASON_LABELS[reason]))
    unsubscribed = any(recipients.is_unsubscribed(identity) for identity in parents)
    if unsubscribed and email_type == "Promotional":
        errors.append(_("Unsubscribed from promotional emails."))
    elif unsubscribed and email_type == "Non-promotional":
        warnings.append(_("This family unsubscribed from promotional emails."))
    if len(parents) > 1:
        warnings.append(_("Multiple parent records share this email."))
    declined = any(target.status == "Declined" for target in group)
    if declined:
        warnings.append(_("A child in this family declined."))
    if (email and email in history["active_emails"]
            or any(target.last_email in history["active_ids"] for target in group)):
        errors.append(_("A campaign email is already in progress."))
    if (email and email in history["sent_emails"]
            or any(target.status in campaigns.STEPS[1:] or target.last_email in history["sent_ids"] for target in group)):
        errors.append(_("This family already received a campaign email."))

    template = templates.get(language)
    prepared = None
    if template:
        courses = sorted({
            course for row in targets for course in (row.courses_text or row.course or "").split(", ") if course
        })
        prepared = _prepared(campaign, account, template, {
            "parent_first_name": greeting["value"], "child_names": child_names, "child_count": len(children),
            "campus": campus or "", "review_link": review_links.get(campus) or "", "classes": ", ".join(courses),
        }, email_type, footer_url)
        if prepared["blanks"]:
            errors.append(_("Empty template values: {0}.").format(", ".join(prepared["blanks"])))
        if not prepared["subject"]:
            errors.append(_("The rendered subject is empty."))
    else:
        errors.append(_("Choose a {0} template.").format(_(language)))

    return {
        "id": first.name, "targets": [row.name for row in targets], "family_targets": [row.name for row in group],
        "parent": parent, "parents": [identity for identity in parents if identity],
        "greeting": greeting, "children": children, "child_names": child_names, "email": email,
        "campus": campus, "campuses": sorted(campuses), "language": language,
        "classes": sorted({row.courses_text or row.course for row in targets if row.courses_text or row.course}),
        "enrolment": sorted({cint(row.is_current) for row in targets}),
        "warnings": list(dict.fromkeys(warnings)), "errors": list(dict.fromkeys(errors)),
        "checked": not (errors or declined), "unsubscribed": unsubscribed,
        "preview": prepared, "template": template.name if template else None,
        "tested_input": _test_hash(template, account, email_type) if template and account else None,
    }


def _values(doctype, names, fieldname):
    if not names:
        return {}
    return dict(frappe.get_all(doctype, filters={"name": ("in", names)}, fields=["name", fieldname], as_list=True))


def _history(campaign):
    history = {key: set() for key in ("active_emails", "active_ids", "sent_emails", "sent_ids")}
    for record in frappe.get_all(
        EMAIL, filters={"campaign": campaign.name, "status": ("in", (*campaigns.IN_FLIGHT, "Sent"))},
        fields=["name", "email", "status"],
    ):
        prefix = "sent" if record.status == "Sent" else "active"
        history[f"{prefix}_emails"].add(record.email)
        history[f"{prefix}_ids"].add(record.name)
    return history


def review(campaign, batch=None, campus=None, email_type=None, templates=None, *, footer_url=None):
    if email_type and email_type not in _email_types(campaign):
        frappe.throw(_("This campaign does not allow that email type."))
    account = None
    problem = _sending_problem(campaign)
    if campaign.email_account:
        try:
            account = _account(campaign.email_account)
        except frappe.ValidationError:
            frappe.clear_messages()
    if not problem and not account:
        problem = _("Select an available outgoing email account without automatic BCC.")
    if not problem and not email_type:
        problem = _("Select an email type.")
    if not batch:
        return {"rows": [], "problem": problem or _("Select a batch.")}

    selected_templates = _templates(campaign, _as_dict(templates) if templates else {})
    targets = campaigns._get_targets({"campaign": campaign.name})
    recipients = campaigns.Recipients(row.parent_record for row in targets)
    seeds = [row for row in targets if row.batch == batch and (not campus or row.campus == campus)]
    targets = seeds + campaigns._siblings(seeds, targets, recipients)
    groups = defaultdict(list)
    for target in sorted(targets, key=lambda row: ((row.student_name or ""), row.name)):
        email = recipients.email(target.parent_record)
        groups[("email", email) if email else ("parent", target.parent_record)].append(target)
    preferred = {
        "Parent": _values("Parent", {row.parent_record for row in targets if row.parent_record}, "preferred_name"),
        "Student": _values("Student", {row.student for row in targets if row.student}, "preferred_name"),
    }
    review_links = _values("Campus", {row.campus for row in targets if row.campus}, "google_review_url")
    history = _history(campaign)
    rows = [
        _row(campaign, group, recipients, preferred, review_links, selected_templates, account, email_type, history, footer_url)
        for group in groups.values()
    ]
    return {
        "rows": sorted((row for row in rows if row), key=lambda row: (row["greeting"]["original"].casefold(), row["id"])),
        "problem": problem,
    }


def _save_preferred(doctype, name, value, original):
    if not name or not isinstance(value, str):
        frappe.throw(_("Select a valid name to edit."))
    cleaned = " ".join(value.split())
    if len(cleaned) > 60:
        frappe.throw(_("Preferred names can be up to 60 characters."))
    saved = None if cleaned == first_word(original) else (cleaned or None)
    if frappe.db.get_value(doctype, name, "preferred_name") != saved:
        frappe.db.set_value(doctype, name, "preferred_name", saved, update_modified=False)


def _selection(value):
    selection = _as_dict(value)
    if selection.keys() - {"batch", "campus", "email_type", "templates"}:
        frappe.throw(_("Invalid campaign email selection."))
    return selection


def edit_rows(campaign, selection, ids, field, value, student=None):
    campaigns.require_open(campaign)
    selection = _selection(selection)
    ids = campaigns.parse_names(ids)
    if not ids or (field != "language" and len(ids) != 1):
        frappe.throw(_("Select rows to update."))
    existing = {row["id"]: row for row in review(campaign, **selection)["rows"]}
    if set(ids) - existing.keys():
        frappe.throw(_("The roster changed. Refresh before editing."))
    for row_id in ids:
        row = existing[row_id]
        if field == "greeting":
            _save_preferred("Parent", row["parent"], value, row["greeting"]["original"])
        elif field == "child":
            child = next((child for child in row["children"] if child["student"] == student), None)
            if not child:
                frappe.throw(_("This student is not on the selected email."))
            _save_preferred("Student", student, value, child["original"])
        elif field == "language" and value in LANGUAGES:
            frappe.db.set_value(campaigns.TARGET, {"name": ("in", row["family_targets"])}, "email_language", value)
        elif field == "campus" and len(row["campuses"]) > 1 and (not value or value in row["campuses"]):
            frappe.db.set_value(campaigns.TARGET, {"name": ("in", row["family_targets"])}, "email_campus", value or None)
        else:
            frappe.throw(_("Invalid campaign email edit."))
    return review(campaign, **selection)


class CampaignQueueBuilder(QueueBuilder):
    def email_html_content(self):
        return self._message


def _build_queue(account, email, prepared, *, reference_name=None):
    frappe.local.outgoing_email_account = {}
    builder = CampaignQueueBuilder(
        recipients=[email], subject=prepared["subject"],
        sender=formataddr((prepared["sender_name"], account.email_id)),
        reply_to=account.email_id, message=prepared["body_html"], text_content=prepared["body_text"],
        reference_doctype=EMAIL, reference_name=reference_name, add_unsubscribe_link=0,
    )
    queue = builder.process()
    if queue and (queue.email_account != account.name or queue.status != "Not Sent"):
        frappe.throw(_("Email Queue did not accept the selected outgoing account."))
    return queue


def _test_hash(template, account, email_type):
    return _digest(template.subject, template.body, account.name, email_type)


def send_test(campaign, selection, email, row_id=None):
    problem = _sending_problem(campaign)
    if problem:
        frappe.throw(problem)
    email = (email or "").strip()
    if not email or validate_email_address(email, throw=False) != email or "," in email:
        frappe.throw(_("Enter one valid test email address."))
    selection = _selection(selection)
    email_type = selection.get("email_type")
    if email_type not in _email_types(campaign):
        frappe.throw(_("Select an email type available for this campaign."))
    account = _account(campaign.email_account, lock=True)
    rows = review(campaign, **selection, footer_url=get_url(f"{UNSUBSCRIBE_PATH}?test=1"))["rows"]
    row = next((row for row in rows if row["id"] == row_id), None) if row_id else next(iter(rows), None)
    if not row or not row["preview"] or row["preview"]["blanks"] or not row["preview"]["subject"]:
        frappe.throw(_("Choose a row with a complete preview."))
    template = frappe.get_doc(TEMPLATE, row["template"])
    template.check_permission("write")
    prepared = dict(row["preview"])
    prepared["subject"] = "[TEST] " + prepared["subject"]
    queue = _build_queue(account, email, prepared)
    if not queue:
        frappe.throw(_("The test recipient is blocked by the Email Queue."))
    # Immediate test sends must not be retried by the ordinary bulk flush after an SMTP failure.
    queue.retry = get_email_retry_limit()
    queue.db_set("retry", queue.retry)
    try:
        queue.send()
    except SMTPAuthenticationError:
        frappe.throw(_("SMTP rejected the login for the selected outgoing account."))
    except Exception as error:
        frappe.throw(_("Test email failed ({0}). Check the outgoing account and SMTP settings.").format(
            type(error).__name__,
        ))
    if frappe.db.get_value("Email Queue", queue.name, "status") != "Sent":
        frappe.throw(_("The Email Queue did not mark the test as Sent."))
    frappe.db.set_value(TEMPLATE, template.name, {
        "tested_hash": row["tested_input"],
        "last_tested_on": now_datetime(), "last_tested_to": email,
    }, update_modified=False)
    return {"sent": True, "template": template.name}


def unsubscribe_preview():
    frappe.respond_as_web_page(_("Test email"), _("This link belongs to a test email and changes no subscription."))
