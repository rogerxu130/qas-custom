"""Campaign Desk roster, previews and email delivery."""

import json
import re
from collections import Counter, defaultdict
from datetime import timedelta
from email.utils import formataddr
from hashlib import sha256
from html import escape
from smtplib import SMTPAuthenticationError

import frappe
from frappe import _
from frappe.email.doctype.email_queue.email_queue import QueueBuilder, get_email_retry_limit
from frappe.query_builder.functions import Count
from frappe.sessions import get_csrf_token
from frappe.utils import cint, get_url, now_datetime, validate_email_address

from qas_custom.services import campaigns
from qas_custom.services.campaign_email_templates import LETTERS, first_word, join_children, preferred_name, render_template
from qas_custom.utils.environment import email_block_reason, outbound_email_enabled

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
MAX_BATCH = 200
MAX_IN_FLIGHT = 20
UNKNOWN_RESULT = "Delivery result unknown. Check the sent mailbox before taking any further action."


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
    if not outbound_email_enabled():
        return email_block_reason()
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


def _templates(campaign, selection, *, lock=False):
    templates = {}
    for language in LANGUAGES:
        name = selection.get(language)
        if not name:
            continue
        template = frappe.get_doc(TEMPLATE, name, for_update=lock)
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


def _row(campaign, group, selected_ids, recipients, preferred, review_links, templates, account,
         email_type, history, footer_url, resend):
    first = group[0]
    parents = sorted({target.parent_record for target in group},
                     key=lambda parent: ((recipients.get(parent)["parent_name"] or "").casefold(), parent or ""))
    parent = next((parent for parent in parents if parent), None)
    email = recipients.email(parent)
    targets = [
        target for target in group if target.status not in campaigns.EXCLUDED_STATUSES
        and (target.name in selected_ids or target.status == "Not sent")
    ]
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
    group_ids = {target.name for target in group}
    if _matches_history(history["active"], email, group_ids):
        errors.append(_("A campaign email is already in progress."))
    if _matches_history(history["failed"], email, group_ids):
        errors.append(_("A previous attempt failed. Check delivery status before proceeding."))
    already_sent = (
        _matches_history(history["sent"], email, group_ids)
        or any(target.status in campaigns.STEPS[1:] for target in group)
    )
    if already_sent:
        if resend and not declined:
            warnings.append(_("Previously sent. Select this row individually to resend."))
        else:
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

    statuses = {target.name: target.status for target in targets}
    preview_hash = _digest(
        email, statuses, parents, template.name, email_type, account.name, prepared,
    ) if prepared and account else None
    return {
        "id": first.name, "targets": [row.name for row in targets], "family_targets": [row.name for row in group],
        "parent": parent, "parents": [identity for identity in parents if identity],
        "greeting": greeting, "children": children, "child_names": child_names, "email": email,
        "campus": campus, "campuses": sorted(campuses), "language": language,
        "classes": sorted({row.courses_text or row.course for row in targets if row.courses_text or row.course}),
        "enrolment": sorted({cint(row.is_current) for row in targets}),
        "warnings": list(dict.fromkeys(warnings)), "errors": list(dict.fromkeys(errors)),
        "checked": not (errors or declined or already_sent), "unsubscribed": unsubscribed,
        "already_sent": already_sent, "target_statuses": statuses, "preview_hash": preview_hash,
        "preview": prepared, "template": template.name if template else None,
        "tested_input": _test_hash(template, account, email_type) if template and account else None,
        "tested_hash": template.tested_hash if template else None,
    }


def _values(doctype, names, fieldname):
    if not names:
        return {}
    return dict(frappe.get_all(doctype, filters={"name": ("in", names)}, fields=["name", fieldname], as_list=True))


def _history(campaign, *, lock):
    history = {status: (set(), set()) for status in ("active", "sent", "failed")}
    records = frappe.db.get_values(
        EMAIL, {"campaign": campaign.name, "status": ("in", (*campaigns.IN_FLIGHT, "Sent", "Failed"))},
        ["email", "status", "targets_json"], as_dict=True, for_update=lock,
    )
    for record in records:
        group = "active" if record.status in campaigns.IN_FLIGHT else record.status.lower()
        emails, targets = history[group]
        emails.add(record.email)
        targets.update(frappe.parse_json(record.targets_json or "[]"))
    return history


def _matches_history(history_group, email, targets):
    emails, history_targets = history_group
    return email in emails or not history_targets.isdisjoint(targets)


def review(campaign, batch=None, campus=None, email_type=None, templates=None, resend=0, *, footer_url=None, lock=False):
    if email_type and email_type not in _email_types(campaign):
        frappe.throw(_("This campaign does not allow that email type."))
    account = None
    problem = _sending_problem(campaign)
    if campaign.email_account:
        try:
            account = _account(campaign.email_account, lock=lock)
        except frappe.ValidationError:
            frappe.clear_messages()
    if not problem and not account:
        problem = _("Select an available outgoing email account without automatic BCC.")
    if not problem and not email_type:
        problem = _("Select an email type.")
    if not batch:
        return {"rows": [], "problem": problem or _("Select a batch.")}

    selected_templates = _templates(campaign, _as_dict(templates) if templates else {}, lock=lock)
    targets = frappe.db.get_values(
        campaigns.TARGET, {"campaign": campaign.name}, campaigns.TARGET_FIELDS, as_dict=True, for_update=lock,
    )
    recipients = campaigns.Recipients(row.parent_record for row in targets)
    seeds = [row for row in targets if row.batch == batch and (not campus or row.campus == campus)]
    selected_ids = {row.name for row in seeds}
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
    history = _history(campaign, lock=lock)
    rows = [
        _row(campaign, group, selected_ids, recipients, preferred, review_links, selected_templates, account,
             email_type, history, footer_url, cint(resend))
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
    if selection.keys() - {"batch", "campus", "email_type", "templates", "resend"}:
        frappe.throw(_("Invalid campaign email selection."))
    return selection


def edit_rows(campaign, selection, ids, field, value, student=None):
    campaigns.require_open(campaign)
    selection = _selection(selection)
    ids = campaigns.parse_names(ids)
    if not ids or (field != "language" and len(ids) != 1):
        frappe.throw(_("Select rows to update."))
    existing = {row["id"]: row for row in review(campaign, **selection, lock=True)["rows"]}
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
    return review(campaign, **selection, lock=True)


class CampaignQueueBuilder(QueueBuilder):
    def email_html_content(self):
        return self._message


def _build_queue(account, email, prepared, *, reference_name=None):
    frappe.local.outgoing_email_account = {}
    builder = CampaignQueueBuilder(
        recipients=[email], subject=prepared.get("subject"),
        sender=formataddr((prepared.get("sender_name"), account.email_id)),
        reply_to=account.email_id, message=prepared.get("body_html"), text_content=prepared.get("body_text"),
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


def _validate_submitted_rows(rows):
    if isinstance(rows, str):
        rows = frappe.parse_json(rows)
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_BATCH:
        frappe.throw(_("Select between 1 and {0} email rows.").format(MAX_BATCH))
    ids = set()
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                or not isinstance(row.get("preview_hash"), str) or row["id"] in ids):
            frappe.throw(_("Invalid email rows. Refresh the preview."))
        ids.add(row["id"])
    return rows


def _body_with_unsubscribe(prepared, language, link):
    old_html, old_text = _footer(language, "Promotional", None)
    new_html, new_text = _footer(language, "Promotional", link)
    ending = "</div></body></html>"
    return (
        prepared["body_html"].removesuffix(old_html + ending) + new_html + ending,
        prepared["body_text"].removesuffix(old_text) + new_text,
    )


def _start_dispatch():
    frappe.enqueue(process_outbox, enqueue_after_commit=True)


def send(campaign, kind, email_type, selection, templates, rows, resend=0):
    if kind != "Initial" or email_type not in _email_types(campaign):
        frappe.throw(_("Select an email type available for this campaign."))
    submitted = _validate_submitted_rows(rows)
    selection = _as_dict(selection)
    result = review(
        campaign, selection.get("batch"), selection.get("campus"), email_type, templates, resend, lock=True,
    )
    if result["problem"]:
        frappe.throw(result["problem"])
    available = {row["id"]: row for row in result["rows"]}
    approved = []
    for item in submitted:
        row = available.get(item["id"])
        if not row or row["preview_hash"] != item["preview_hash"]:
            frappe.throw(_("The roster or email changed. Refresh and review it before sending."))
        if row["errors"]:
            frappe.throw(_("An email is no longer eligible. Refresh the recipient list."))
        if not row["tested_input"] or row["tested_input"] != row["tested_hash"]:
            frappe.throw(_("Send a fresh test for every selected language before sending this batch."))
        approved.append(row)

    for row in approved:
        prepared = row["preview"]
        token = frappe.generate_hash(length=40) if email_type == "Promotional" else None
        body_html, body_text = prepared["body_html"], prepared["body_text"]
        if token:
            body_html, body_text = _body_with_unsubscribe(
                prepared, row["language"], get_url(f"{UNSUBSCRIBE_PATH}?token={token}"),
            )
        dedupe_key = _digest(campaign.name, kind, row["email"])
        if row["already_sent"]:
            dedupe_key = _digest(dedupe_key, frappe.generate_hash(length=16))
        record = frappe.get_doc({
            "doctype": EMAIL, "campaign": campaign.name, "kind": kind, "template": row["template"],
            "email_account": campaign.email_account, "email_type": email_type, "status": "Pending",
            "email": row["email"], "greeting_name": row["greeting"]["value"], "child_names": row["child_names"],
            "language": row["language"], "targets_json": json.dumps(row["targets"]),
            "parents_json": json.dumps(row["parents"]), "target_statuses_json": json.dumps(row["target_statuses"]),
            "sender_name": prepared["sender_name"], "sender_email": prepared["sender_email"],
            "subject": prepared["subject"], "body_html": body_html, "body_text": body_text,
            "requested_by": frappe.session.user, "requested_at": now_datetime(),
            "unsubscribe_token": token, "dedupe_key": dedupe_key,
        })
        record.flags.campaign_delivery = True
        record.insert(ignore_permissions=True)
        frappe.db.set_value(campaigns.TARGET, {"name": ("in", row["targets"])}, "last_email", record.name)
    _start_dispatch()
    return {"queued": len(approved)}


def delivery_status(campaign):
    counts = frappe._dict(Pending=0, Queued=0, Sent=0, Failed=0, Skipped=0, Cancelled=0)
    for row in frappe.get_all(
        EMAIL, filters={"campaign": campaign.name}, fields=["status", "count(name) as count"], group_by="status",
    ):
        counts[row.status] = row.count
    failed = frappe.get_all(
        EMAIL, filters={"campaign": campaign.name, "status": "Failed"},
        fields=["name", "error"], order_by="requested_at desc", limit=200,
    )
    for row in failed:
        row.retryable = row.error != UNKNOWN_RESULT
    return {"counts": counts, "failed": failed}


def cancel_pending(campaign):
    names = frappe.db.get_values(
        EMAIL, {"campaign": campaign.name, "status": "Pending"}, "name", pluck=True, for_update=True,
    )
    if names:
        frappe.db.set_value(EMAIL, {"name": ("in", names)}, {
            "status": "Cancelled", "dedupe_key": None, "error": None,
        })
    return {"cancelled": len(names)}


def retry_failed(campaign, name):
    record = frappe.get_doc(EMAIL, name, for_update=True)
    if record.campaign != campaign.name or record.status != "Failed" or record.error == UNKNOWN_RESULT:
        frappe.throw(_("This campaign email cannot be retried."))
    problem = _sending_problem(campaign)
    if problem:
        frappe.throw(problem)
    if record.email_queue and not frappe.db.exists("Email Queue", record.email_queue):
        frappe.db.set_value(EMAIL, name, "error", UNKNOWN_RESULT)
        return {"retried": False, "reason": _(UNKNOWN_RESULT)}
    frappe.db.set_value(EMAIL, name, {"status": "Pending", "error": None})
    _start_dispatch()
    return {"retried": True}


def _update_target_delivery(record, sent_at):
    for name in frappe.parse_json(record.targets_json or "[]"):
        if not frappe.db.exists(campaigns.TARGET, name):
            continue
        target = frappe.get_doc(campaigns.TARGET, name)
        if target.status == "Not sent":
            target.status = "Sent"
            target.sent_date = sent_at.date()
            target.sent_note = "Sent by system"
            target.sent_template = record.template
        elif not target.sent_date:
            target.sent_date = sent_at.date()
        else:
            continue
        target.flags.campaign_delivery = True
        target.save(ignore_permissions=True)


def _write_back(record):
    queue = frappe.db.get_value(
        "Email Queue", record.email_queue, ["status", "modified"], as_dict=True, for_update=True,
    ) if record.email_queue else None
    if not queue:
        frappe.db.set_value(EMAIL, record.name, {"status": "Failed", "error": UNKNOWN_RESULT})
    elif queue.status == "Error":
        frappe.db.set_value(EMAIL, record.name, {"status": "Failed", "error": "The email server or Email Queue reported a failure."})
    elif queue.status == "Sent":
        _update_target_delivery(record, queue.modified)
        frappe.db.set_value(EMAIL, record.name, {"status": "Sent", "sent_at": queue.modified, "error": None})


def _live_problem(campaign, record):
    if campaign.status != "Active":
        return "Campaign is no longer Active."
    if record.email_type not in _email_types(campaign):
        return "This campaign no longer allows the selected email type."
    expected = frappe.parse_json(record.target_statuses_json or "{}")
    names = frappe.parse_json(record.targets_json or "[]")
    live = frappe.db.get_values(
        campaigns.TARGET, {"campaign": campaign.name, "name": ("in", names)},
        ["name", "status", "parent_record"], as_dict=True, for_update=True,
    )
    if not names or expected != {row.name: row.status for row in live}:
        return "A target changed status or was removed."
    parents = set(frappe.parse_json(record.parents_json or "[]")) | {row.parent_record for row in live}
    if not parents or None in parents:
        return "A target no longer has a parent."
    frappe.db.get_values("Parent", {"name": ("in", sorted(parents))}, "name", for_update=True)
    recipients = campaigns.Recipients(parents)
    for parent in parents:
        if recipients.reason(parent, check_unsubscribe=False) or recipients.email(parent) != record.email:
            return "A parent is inactive or the email address changed."
        if record.email_type == "Promotional" and recipients.is_unsubscribed(parent):
            return "Unsubscribed from promotional emails."
    return None


def _skip(record, reason):
    frappe.db.set_value(EMAIL, record.name, {"status": "Skipped", "error": reason, "dedupe_key": None})


def _queue_pending(campaign, record):
    reason = _live_problem(campaign, record)
    if reason:
        _skip(record, reason)
        return False
    frappe.db.savepoint("campaign_build")
    try:
        account = _account(record.email_account, lock=True)
        if account.email_id != record.sender_email or (account.always_use_account_name_as_sender_name
                                                        and account.name != record.sender_name):
            frappe.throw(_("The sender address or name changed."))
        if record.email_queue:
            queue = frappe.db.get_value(
                "Email Queue", record.email_queue, ["name", "status", "email_account"], as_dict=True, for_update=True,
            )
            if not queue:
                frappe.db.set_value(EMAIL, record.name, {"status": "Failed", "error": UNKNOWN_RESULT})
                return False
            if queue.status != "Error" or queue.email_account != account.name:
                frappe.throw(_("The Email Queue entry cannot be retried."))
            # Apply Frappe's subscription check even when reusing the original queue.
            builder = CampaignQueueBuilder(recipients=[record.email], reference_doctype=EMAIL, reference_name=record.name)
            if not builder.final_recipients():
                _skip(record, "The address is blocked by Email Queue subscriptions.")
                return False
            frappe.db.set_value("Email Queue", queue.name, {"status": "Not Sent", "retry": 0, "error": None})
        else:
            queue = _build_queue(account, record.email, record, reference_name=record.name)
            if not queue:
                _skip(record, "The address is blocked by Email Queue subscriptions.")
                return False
        frappe.db.set_value(EMAIL, record.name, {"status": "Queued", "email_queue": queue.name, "error": None})
    except Exception:
        frappe.db.rollback(save_point="campaign_build")
        frappe.clear_messages()
        frappe.db.set_value(EMAIL, record.name, {"status": "Failed", "error": "The sender or Email Queue rejected this email."})
        return False
    return True


def _queue_capacity():
    queue = frappe.qb.DocType("Email Queue")
    minute_ago = now_datetime() - timedelta(minutes=1)
    count = frappe.qb.from_(queue).select(Count(queue.name)).where(
        (queue.reference_doctype == EMAIL) & queue.reference_name.isnotnull() & (queue.reference_name != "")
        & (queue.status.isin(("Not Sent", "Sending", "Partially Sent")) | (queue.creation >= minute_ago)
           | ((queue.status == "Sent") & (queue.modified >= minute_ago)))
    ).run()[0][0]
    return max(0, MAX_IN_FLIGHT - count)


def _process_record(row, expected_status):
    campaign = frappe.get_doc(campaigns.CAMPAIGN, row.campaign, for_update=True)
    record = frappe.get_doc(EMAIL, row.name, for_update=True)
    if record.status != expected_status:
        return False
    if expected_status == "Queued":
        _write_back(record)
        return False
    return _queue_pending(campaign, record)


def process_outbox():
    """Reconcile Frappe queue results and stage a bounded number of new emails."""
    if not outbound_email_enabled():
        return
    # The DB lock spans the intentional commits below, including when multiple workers run.
    mutex = _digest(frappe.local.site, "qas_campaign_email_outbox")
    if not frappe.db.sql("select get_lock(%s, 0)", mutex)[0][0]:
        return
    try:
        for status in ("Queued", "Pending"):
            if status == "Pending" and _mail_problem():
                break
            available = _queue_capacity() if status == "Pending" else None
            rows = frappe.get_all(
                EMAIL, filters={"status": status}, fields=["name", "campaign"],
                order_by="requested_at asc, name asc", limit=MAX_BATCH if status == "Pending" else 0,
            )
            frappe.db.commit()
            for row in rows:
                if available == 0:
                    break
                try:
                    queued = _process_record(row, status)
                    frappe.db.commit()
                    if queued:
                        available -= 1
                except Exception as error:
                    frappe.db.rollback()
                    frappe.log_error(
                        title="Campaign outbox processing failed",
                        message=f"{row.name}: {type(error).__name__}",
                    )
                    frappe.db.commit()
    finally:
        frappe.db.sql("select release_lock(%s)", mutex)


def _family_opt_out(parents, targets, email):
    if email:
        frappe.db.set_value(EMAIL, {"email": email, "email_type": "Promotional", "status": "Pending"}, {
            "status": "Cancelled", "dedupe_key": None, "error": "Unsubscribed from promotional emails.",
        })
    for parent in parents:
        frappe.db.set_value("Parent", parent, "mass_email_unsubscribed", 1, update_modified=False)
    for name in targets:
        if not frappe.db.exists(campaigns.TARGET, name):
            continue
        target = frappe.get_doc(campaigns.TARGET, name, for_update=True)
        if target.status in ("Not sent", "Sent"):
            target.status = "Declined"
            target.flags.campaign_delivery = True
            target.save(ignore_permissions=True)


def set_family_subscription(target, unsubscribe):
    campaign = campaigns.campaign_doc(target.campaign, lock=True, permission="write")
    others = campaigns._get_targets({"campaign": campaign.name})
    recipients = campaigns.Recipients(row.parent_record for row in others)
    family = [target, *campaigns._siblings([target], others, recipients)]
    parents = sorted({row.parent_record for row in family if row.parent_record})
    if cint(unsubscribe):
        _family_opt_out(parents, [row.name for row in family], recipients.email(target.parent_record))
    else:
        for parent in parents:
            frappe.db.set_value("Parent", parent, "mass_email_unsubscribed", 0, update_modified=False)


def unsubscribe_request(token=None, test=None):
    if cint(test):
        unsubscribe_preview()
        return
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9]{40}", token):
        _unsubscribe_invalid()
        return
    identity = frappe.db.get_value(
        EMAIL, {"unsubscribe_token": token, "email_type": "Promotional"},
        ["name", "campaign", "status", "unsubscribed_at"], as_dict=True,
    )
    eligible_statuses = ("Queued", "Sent", "Failed")
    if not identity or (not identity.unsubscribed_at and identity.status not in eligible_statuses):
        _unsubscribe_invalid()
        return
    if frappe.request.method == "POST":
        frappe.get_doc(campaigns.CAMPAIGN, identity.campaign, for_update=True)
        record = frappe.get_doc(EMAIL, identity.name, for_update=True)
        if (record.unsubscribe_token != token or (
            not record.unsubscribed_at and record.status not in eligible_statuses
        )):
            _unsubscribe_invalid()
            return
        if not record.unsubscribed_at:
            _family_opt_out(
                frappe.parse_json(record.parents_json or "[]"),
                frappe.parse_json(record.targets_json or "[]"), record.email,
            )
            frappe.db.set_value(EMAIL, record.name, "unsubscribed_at", now_datetime())
        frappe.respond_as_web_page(
            _("Unsubscribed"), _("You are unsubscribed from promotional emails."), success=True,
        )
        return
    form = (
        f'<form action="{UNSUBSCRIBE_PATH}" method="post">'
        f'<input type="hidden" name="token" value="{escape(token, quote=True)}">'
        f'<input type="hidden" name="csrf_token" value="{escape(get_csrf_token() or "", quote=True)}">'
        f'<button class="btn btn-primary" type="submit">{escape(_("Confirm unsubscribe"))}</button></form>'
    )
    frappe.respond_as_web_page(_("Unsubscribe from promotional emails"), form, primary_action=None)


def _unsubscribe_invalid():
    frappe.respond_as_web_page(
        _("Unsubscribe from promotional emails"), _("This unsubscribe link is unavailable."), primary_action=None,
    )
