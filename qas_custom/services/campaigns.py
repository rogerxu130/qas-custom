"""Campaign rosters, recipient eligibility and bulk actions for Frappe Desk."""

import re
from collections import Counter, defaultdict
from html import unescape
from io import BytesIO
from pathlib import PurePath

import frappe
from frappe import _
from frappe.utils import cint, getdate, nowdate, strip_html, validate_email_address
from frappe.utils.xlsxutils import make_xlsx
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from PIL import Image, UnidentifiedImageError

from qas_custom.services.parent_emails import _parent_recipient, _safe_csv_value

CAMPAIGN = "QAS Campaign"
TARGET = "QAS Campaign Target"
CAMPAIGN_EMAIL = "QAS Campaign Email"
IN_FLIGHT = ("Pending", "Queued")
STEPS = ("Not sent", "Sent", "Responded", "Incentive ready", "Incentive delivered")
EXCLUDED_STATUSES = ("Declined", "Not eligible")
REASONS = ("no_parent", "unsubscribed", "inactive", "invalid_email", "excluded_status")
REASON_LABELS = {
    "no_parent": "No linked parent",
    "unsubscribed": "Parent unsubscribed from promotional emails",
    "inactive": "Inactive parent",
    "invalid_email": "No valid parent email",
    "excluded_status": "Declined or not eligible",
}
TARGET_FIELDS = (
    "name", "campaign", "student", "student_name", "parent_record", "parent_name",
    "campus", "course", "courses_text", "batch", "status", "status_label", "is_current",
    "latest_comment", "last_email", "email_language", "email_campus",
)
SNAPSHOT_FIELDS = (
    "student_name", "parent_name", "campus", "course", "courses_text",
    "selected_terms", "latest_term", "is_current",
)


def require_admin():
    if not {"School Admin", "System Manager"}.intersection(frappe.get_roles()):
        frappe.throw(_("Only School Admin and System Manager can access campaigns."), frappe.PermissionError)


def campaign_doc(name, *, lock=False, permission="read"):
    if not name:
        frappe.throw(_("Select a campaign."))
    doc = frappe.get_doc(CAMPAIGN, name, for_update=lock)
    doc.check_permission(permission)
    return doc


def overview(campaign=None):
    """List campaigns (or one) with their target count per status, using the caller's DocType permissions."""
    rows = frappe.get_list(
        CAMPAIGN, filters={"name": campaign} if campaign else {},
        fields=["name", "status", "start_date", "end_date"], order_by="modified desc", limit_page_length=0,
    )
    counts = defaultdict(Counter)
    for row in frappe.get_list(
        TARGET, filters={"campaign": campaign} if campaign else {},
        fields=["campaign", "status", "count(name) as total"], group_by="campaign, status",
        order_by="campaign asc", limit_page_length=0,
    ):
        counts[row.campaign][row.status] = row.total
    order = {"Active": 0, "Draft": 1}
    return [{
        **row, "total": sum(counts[row.name].values()),
        "counts": [{"status": status, "count": counts[row.name][status]} for status in STEPS + EXCLUDED_STATUSES],
    } for row in sorted(rows, key=lambda row: order.get(row.status, 2))]


def can_view():
    return bool(frappe.has_permission(CAMPAIGN, "read") and frappe.has_permission(TARGET, "read"))


def require_open(campaign):
    if campaign.status == "Closed":
        frappe.throw(_("This campaign is closed. Set it back to Active to make changes."))


def require_student_campaign(campaign):
    require_open(campaign)
    if campaign.target_unit != "Student":
        frappe.throw(_("Importing students for Family campaigns will be supported in version 2."))


def parse_names(value):
    if isinstance(value, str):
        try:
            value = frappe.parse_json(value)
        except ValueError:
            frappe.throw(_("Expected a list of selections."))
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or any(not isinstance(item, str) or not item for item in value):
        frappe.throw(_("Expected a list of selections."))
    return list(dict.fromkeys(value))


def end_roster(terms):
    if not terms:
        return []
    return frappe.db.sql(
        """
        WITH bounds AS (
            SELECT s.weekly_timeslot, MAX(s.session_date) AS last_day
            FROM `tabCourse Sessions` s
            JOIN `tabWeekly Timeslot` w ON w.name = s.weekly_timeslot
            JOIN `tabTerm` t ON t.name = w.term
            WHERE w.term IN %(terms)s AND s.status <> 'Cancelled'
                AND s.session_date >= t.end_date - INTERVAL 13 DAY
            GROUP BY s.weekly_timeslot
        )
        SELECT DISTINCT t.name AS term, t.start_date, a.student, w.name AS weekly_timeslot,
            w.campus, w.course, s.session_date AS last_day, s.name AS course_session
        FROM `tabClass Attendance Entry` a
        JOIN `tabCourse Sessions` s ON s.name = a.course_session AND s.status <> 'Cancelled'
        JOIN `tabWeekly Timeslot` w ON w.name = s.weekly_timeslot
        JOIN `tabTerm` t ON t.name = w.term
        JOIN bounds b ON b.weekly_timeslot = w.name AND b.last_day = s.session_date
        WHERE a.enrollment_type = 'Full-Term' AND a.status <> 'Cancelled'
        """,
        {"terms": tuple(terms)}, as_dict=True,
    )


class Roster:
    def __init__(self):
        started = frappe.get_all("Term", filters={"start_date": ("<=", nowdate())},
                                 pluck="name", order_by="start_date desc, name asc")
        self.by_term = defaultdict(set)
        self.by_student = defaultdict(lambda: defaultdict(list))
        for row in end_roster(started):
            if row.student:
                self.by_term[row.term].add(row.student)
                self.by_student[row.student][row.term].append(row)
        self.terms = [term for term in started if term in self.by_term]
        self.reference = next(iter(self.terms), None)

    def snapshot(self, student, selected_terms=()):
        history = self.by_student.get(student, {})
        latest_term = next((term for term in self.terms if term in history), None)
        classes = history.get(latest_term, [])
        primary_class = min(classes, key=lambda row: (-getdate(row.last_day).toordinal(), row.weekly_timeslot),
                            default=frappe._dict())
        courses = {row.course for row in classes if row.course}
        snapshot = {
            "campus": primary_class.campus, "course": primary_class.course,
            "courses_text": ", ".join(sorted(courses)), "latest_term": latest_term,
            "selected_terms": ", ".join(term for term in self.terms
                                        if term in selected_terms and term in history),
            "is_current": int(student in self.by_term.get(self.reference, ())),
        }
        return snapshot, courses


def roster_options(campaign):
    require_student_campaign(campaign)
    roster = Roster()
    classes = [row for history in roster.by_student.values() for rows in history.values() for row in rows]
    return {
        "terms": roster.terms, "reference_term": roster.reference,
        "campuses": sorted({row.campus for row in classes if row.campus}),
        "courses": sorted({row.course for row in classes if row.course}),
    }


def _recipient(parent):
    recipient = _parent_recipient(parent, students=[], student_ids=[], match_reasons=[])
    # The shared helper also accepts address lists. Campaign rows represent one mailbox.
    parsed = validate_email_address(recipient["email"], throw=False)
    recipient["addresses"] = tuple(address.lower() for address in parsed.split(", ") if address)
    return recipient


def _email(recipient):
    addresses = recipient["addresses"]
    return addresses[0] if len(addresses) == 1 else ""


class Recipients:
    """Resolve live Parent records once per operation, including shared-address opt-outs."""

    def __init__(self, parents):
        self.rows = {parent: _recipient(parent) for parent in set(parents)}
        self.unsubscribed = set()
        if frappe.get_meta("Parent").has_field("mass_email_unsubscribed"):
            opted_out = frappe.get_all("Parent", filters={"mass_email_unsubscribed": 1}, pluck="name")
            for parent in opted_out:
                self.unsubscribed.update(self.get(parent)["addresses"])

    def get(self, parent):
        if parent not in self.rows:
            self.rows[parent] = _recipient(parent)
        return self.rows[parent]

    def email(self, parent):
        return _email(self.get(parent))

    def is_unsubscribed(self, parent):
        recipient = self.get(parent)
        return (recipient.get("reason") == "Parent unsubscribed from mass emails."
                or bool(self.unsubscribed.intersection(recipient["addresses"])))

    def reason(self, parent, *, check_unsubscribe=True):
        recipient = self.get(parent)
        raw_reason = recipient.get("reason")
        if raw_reason == "Parent record was not found.":
            return "no_parent"
        if check_unsubscribe and self.is_unsubscribed(parent):
            return "unsubscribed"
        if raw_reason == "Parent is inactive.":
            return "inactive"
        if not self.email(parent):
            return "invalid_email"
        return None


def require_recipient(parent, recipients=None, *, check_unsubscribe=True):
    if recipients is None:
        recipients = Recipients([parent])
    reason = recipients.reason(parent, check_unsubscribe=check_unsubscribe)
    if reason:
        frappe.throw(_(REASON_LABELS[reason]))
    return recipients.get(parent)


def _student_rows(names):
    if not names:
        return {}
    return {
        row.name: row for row in frappe.get_all(
            "Student", filters={"name": ("in", sorted(names))}, fields=["name", "student_name", "guardian"],
        )
    }


def _import_candidates(campaign, terms, campuses=None, courses=None, only_current=0, *, lock=False):
    require_student_campaign(campaign)
    terms, campuses, courses = map(parse_names, (terms, campuses, courses))
    roster = Roster()
    if not terms or set(terms) - set(roster.terms):
        frappe.throw(_("Select at least one started term with an end-of-term roster."))
    students = set().union(*(roster.by_term[term] for term in terms))
    filtered = {}
    for student in sorted(students):
        snapshot, student_courses = roster.snapshot(student, terms)
        if campuses and snapshot["campus"] not in campuses:
            continue
        if courses and not student_courses.intersection(courses):
            continue
        filtered[student] = snapshot

    per_term = {term: len(roster.by_term[term].intersection(filtered)) for term in terms}
    if cint(only_current):
        filtered = {student: snapshot for student, snapshot in filtered.items() if snapshot["is_current"]}

    student_rows = _student_rows(filtered)
    recipients = Recipients(row.guardian for row in student_rows.values())
    existing = set(frappe.db.get_values(TARGET, {"campaign": campaign.name}, "student",
                                        pluck=True, for_update=lock))
    exclusions = Counter()
    eligible_emails = set()
    unsubscribed_emails = set()
    candidates = {}
    skipped = 0
    for student, snapshot in filtered.items():
        record = student_rows.get(student, frappe._dict())
        reason = recipients.reason(record.guardian, check_unsubscribe=False)
        if not reason:
            address = recipients.email(record.guardian)
            eligible_emails.add(address)
            if recipients.is_unsubscribed(record.guardian):
                unsubscribed_emails.add(address)
        if student in existing:
            skipped += 1
        elif reason:
            exclusions[reason] += 1
        else:
            candidates[student] = (record, snapshot)
    summary = {
        "matched_students": len(filtered), "matched_emails": len(eligible_emails),
        "current_students": sum(snapshot["is_current"] for snapshot in filtered.values()),
        "reference_term": roster.reference, "per_term": per_term, "existing": skipped,
        "exclusions": {reason: exclusions[reason] for reason in REASONS
                       if reason not in ("unsubscribed", "excluded_status")},
        "unsubscribed_emails": len(unsubscribed_emails),
        "to_add": len(candidates),
    }
    return summary, candidates, recipients


def preview_import(campaign, **filters):
    return _import_candidates(campaign, **filters)[0]


def import_students(campaign, **filters):
    summary, candidates, recipients = _import_candidates(campaign, lock=True, **filters)
    for student, snapshot in candidates.values():
        _insert_student(campaign, student, snapshot, recipients)
    return {"added": len(candidates), "skipped": summary["existing"], "exclusions": summary["exclusions"]}


def _insert_student(campaign, student, snapshot, recipients):
    doc = frappe.new_doc(TARGET)
    doc.update({"campaign": campaign.name, "student": student.name})
    doc.flags.campaign_snapshot = snapshot
    doc.flags.campaign_recipients = recipients
    doc.flags.campaign_student = student
    return doc.insert()


def add_student(campaign, student):
    require_student_campaign(campaign)
    record = _student_rows([student]).get(student)
    if not record:
        frappe.throw(_("Student was not found."))
    name = frappe.db.get_value(TARGET, {"campaign": campaign.name, "student": student}, "name", for_update=True)
    if name:
        frappe.throw(_("This student is already in the campaign."))
    recipients = Recipients([record.guardian])
    require_recipient(record.guardian, recipients, check_unsubscribe=False)
    snapshot, _courses = Roster().snapshot(student)
    target = _insert_student(campaign, record, snapshot, recipients)
    return {"target": target.name, "has_roster": bool(snapshot["latest_term"])}


def search_students(campaign, text):
    require_student_campaign(campaign)
    text = (text or "").strip()[:100]
    if len(text) < 2:
        return []
    pattern = "%" + text.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    return frappe.db.sql(
        """
        SELECT s.name AS student, s.student_name, p.parent_name
        FROM `tabStudent` s
        LEFT JOIN `tabParent` p ON p.name = s.guardian
        WHERE s.student_name LIKE %(pattern)s ESCAPE '!' OR p.parent_name LIKE %(pattern)s ESCAPE '!'
        ORDER BY s.student_name, p.parent_name, s.name
        LIMIT 20
        """,
        {"pattern": pattern}, as_dict=True,
    )


def search_parents_by_email(text):
    """Find campaign parents by the address that would receive their email today."""
    text = (text or "").strip().lower()[:140]
    if not text:
        return []
    parents = frappe.get_all(TARGET, filters={"parent_record": ("is", "set")},
                             pluck="parent_record", distinct=True, order_by="parent_record asc")
    return [parent for parent in parents if text in (_recipient(parent)["email"] or "").lower()]


def _targets(names):
    names = parse_names(names)
    if not names:
        frappe.throw(_("Select at least one target."))
    rows = _get_targets({"name": ("in", names)})
    if len(rows) != len(names):
        frappe.throw(_("One or more selected targets no longer exist."))
    campaigns = {row.campaign for row in rows}
    if len(campaigns) != 1:
        frappe.throw(_("Select targets from a single campaign."))
    return next(iter(campaigns)), rows


def _get_targets(filters):
    return frappe.get_all(TARGET, filters=filters, fields=TARGET_FIELDS, order_by="parent_name asc, name asc")


def _siblings(rows, others, recipients):
    parents = {row.parent_record for row in rows}
    emails = {recipients.email(parent) for parent in parents} - {""}
    names = {row.name for row in rows}
    return [row for row in others if row.name not in names
            and (row.parent_record in parents or recipients.email(row.parent_record) in emails)]


def _selection(campaign, selected, operation):
    others = _get_targets({"campaign": campaign.name})
    recipients = Recipients(row.parent_record for row in others)
    siblings = _siblings(selected, others, recipients)
    if operation == "export":
        siblings = [row for row in siblings if row.status == "Not sent"]
    if operation == "sent":
        siblings = [row for row in siblings if row.status in ("Not sent", "Sent")]
    return siblings, recipients


def selection_summary(names, operation):
    if operation not in ("batch", "export", "sent"):
        frappe.throw(_("Unknown campaign action."))
    campaign_name, selected = _targets(names)
    campaign = campaign_doc(campaign_name)
    if operation != "export":
        require_open(campaign)
    siblings, recipients = _selection(campaign, selected, operation)
    return {
        "students": len(selected),
        "emails": len({recipients.email(row.parent_record) for row in selected
                       if not recipients.reason(row.parent_record)}),
        "siblings": len(siblings),
        "previously_sent": sum(row.status != "Not sent" for row in selected),
    }


def target_context(target):
    doc = frappe.get_doc(TARGET, target)
    doc.check_permission("read")
    campaign = campaign_doc(doc.campaign)
    all_rows = _get_targets({"campaign": campaign.name})
    recipients = Recipients(row.parent_record for row in all_rows)
    siblings = _siblings([doc], all_rows, recipients)
    return {
        "closed": campaign.status == "Closed", "has_incentive": cint(campaign.has_incentive),
        "unsubscribed": recipients.is_unsubscribed(doc.parent_record)
        or bool(cint(frappe.db.get_value("Parent", doc.parent_record, "mass_email_unsubscribed"))),
        "action_label": campaign.action_label,
        "siblings": [{field: row[field] for field in
                      ("name", "student_name", "campus", "status_label", "latest_comment")} for row in siblings],
    }


def _batch_update(rows, values, recipients=None):
    for row in rows:
        doc = frappe.get_doc(TARGET, row.name)
        doc.update(values)
        doc.flags.campaign_recipients = recipients
        try:
            doc.save()
        except frappe.ValidationError:
            # Frappe already queued the specific validation message.
            frappe.throw(_("Could not update target {0}. The whole operation was rolled back.").format(row.name))
        except frappe.PermissionError:
            frappe.throw(_("You cannot update target {0}.").format(row.name), frappe.PermissionError)


def bulk_update(names, operation, batch=None, status=None, include_siblings=1,
                sent_date=None, sent_note=None, update_already_sent=0):
    campaign_name, _selected = _targets(names)
    campaign = campaign_doc(campaign_name, lock=True, permission="write")
    require_open(campaign)
    # Use current locking reads after acquiring the campaign lock, even if this
    # transaction already read a selection while another import was committing.
    if operation not in ("batch", "sent", "status"):
        frappe.throw(_("Unknown campaign action."))
    selected_names = parse_names(names)
    all_rows = frappe.db.get_values(TARGET, {"campaign": campaign.name}, TARGET_FIELDS,
                                    as_dict=True, for_update=True)
    selected = [row for row in all_rows if row.name in selected_names]
    if len(selected) != len(selected_names):
        frappe.throw(_("One or more selected targets no longer exist."))
    selected.sort(key=lambda row: row.name)
    recipients = None
    if operation in ("batch", "sent"):
        recipients = Recipients(row.parent_record for row in all_rows)
        if cint(include_siblings):
            siblings = _siblings(selected, all_rows, recipients)
            statuses = ("Not sent", "Sent") if cint(update_already_sent) else ("Not sent",)
            selected += [row for row in siblings if operation == "batch" or row.status in statuses]

    if operation == "batch":
        _batch_update(selected, {"batch": (batch or "").strip() or None})
        return {"updated": len(selected)}
    if operation == "status":
        if status not in STEPS + EXCLUDED_STATUSES:
            frappe.throw(_("Select a valid status."))
        _batch_update(selected, {"status": status})
        return {"updated": len(selected)}

    today = getdate(nowdate())
    sent_date = getdate(sent_date) if sent_date else today
    if sent_date > today:
        frappe.throw(_("Sent date cannot be later than today."))
    statuses = ("Not sent", "Sent") if cint(update_already_sent) else ("Not sent",)
    candidates = [row for row in selected if row.status in statuses]
    in_flight = frappe.db.get_values(
        CAMPAIGN_EMAIL, {"campaign": campaign.name, "status": ("in", IN_FLIGHT)},
        ["name", "email"], as_dict=True, for_update=True,
    )
    active_names = {row.name for row in in_flight}
    active_emails = {row.email for row in in_flight}
    to_update, skipped = [], []
    for row in candidates:
        reason = recipients.reason(row.parent_record)
        if row.last_email in active_names or recipients.email(row.parent_record) in active_emails:
            reason = "sending"
        if reason:
            skipped.append({"target": row.name, "student_name": row.student_name, "reason": reason})
        else:
            to_update.append(row)
    sent_values = {"status": "Sent", "sent_date": sent_date}
    note = (sent_note or "").strip()
    if note:
        _batch_update(to_update, {**sent_values, "sent_note": note}, recipients)
    else:
        _batch_update([row for row in to_update if row.status == "Sent"], sent_values, recipients)
        _batch_update(
            [row for row in to_update if row.status == "Not sent"], {**sent_values, "sent_note": None}, recipients,
        )
    return {"updated": len(to_update), "already_sent": len(selected) - len(candidates), "skipped": skipped}


def batch_options(campaign):
    rows = _get_targets({"campaign": campaign.name, "status": "Not sent"})
    return {
        "batches": sorted({row.batch for row in rows if row.batch}),
        "campuses": sorted({row.campus for row in rows if row.campus}),
    }


def _export_selection(names=None, campaign=None, batch=None, campus=None, include_siblings=1):
    if names is not None:
        campaign_name, rows = _targets(names)
        doc = campaign_doc(campaign_name)
        siblings, recipients = _selection(doc, rows, "export")
        if cint(include_siblings):
            rows += siblings
        return doc, rows, recipients
    doc = campaign_doc(campaign)
    if not batch:
        frappe.throw(_("Select a batch."))
    filters = {"campaign": doc.name, "batch": batch, "status": "Not sent"}
    if campus:
        filters["campus"] = campus
    rows = _get_targets(filters)
    return doc, rows, Recipients(row.parent_record for row in rows)


def export_data(**selection):
    campaign, rows, recipients = _export_selection(**selection)
    excluded = Counter()
    excluded_email_keys = set()
    groups = defaultdict(list)
    for row in rows:
        reason = "excluded_status" if row.status in EXCLUDED_STATUSES else recipients.reason(row.parent_record)
        email = recipients.email(row.parent_record)
        if reason:
            excluded[reason] += 1
            if email:
                excluded_email_keys.add(email)
        else:
            groups[email].append(row)

    def join(values):
        return ", ".join(sorted({value for value in values if value}, key=lambda value: (value.casefold(), value)))

    headers = ["Parent name", "Email", "Children", "Campus", "Course", "Batch", "Currently enrolled"]
    data = []
    for email, children in groups.items():
        current = {cint(row.is_current) for row in children}
        data.append([
            join(recipients.get(row.parent_record)["parent_name"] for row in children),
            email, join(row.student_name for row in children), join(row.campus for row in children),
            join(course.strip() for row in children for course in (row.courses_text or row.course or "").split(", ")),
            join(row.batch for row in children), "Mixed" if len(current) > 1 else ("Yes" if 1 in current else "No"),
        ])
    data.sort(key=lambda row: (row[0].casefold(), row[1]))
    batches = {row.batch for group in groups.values() for row in group}
    batch = selection.get("batch") or (next(iter(batches)) if len(batches) == 1 else None)
    stem = f"{campaign.campaign_name}_batch-{batch or 'selection'}_{nowdate()}"
    filename = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", stem).strip(" .") + ".xlsx"
    summary = {
        "emails": len(data), "excluded_targets": sum(excluded.values()),
        "excluded_emails": len(excluded_email_keys - groups.keys()),
        "exclusions": dict(excluded),
        "previously_sent": sum(row.status != "Not sent" for group in groups.values() for row in group),
    }
    return summary, [headers] + [[_safe_csv_value(ILLEGAL_CHARACTERS_RE.sub("", cell)) for cell in row] for row in data], filename


def export_xlsx(**selection):
    summary, data, filename = export_data(**selection)
    if not summary["emails"]:
        frappe.throw(_("There are no eligible recipients to export."))
    frappe.response.filename = filename
    frappe.response.filecontent = make_xlsx(data, "Data Export").getvalue()
    frappe.response.type = "binary"


def record_response(target, screenshots, confirm_without_screenshots=0):
    campaign_name = frappe.db.get_value(TARGET, target, "campaign") if target else None
    campaign = campaign_doc(campaign_name, lock=True, permission="write")
    require_open(campaign)
    doc = frappe.get_doc(TARGET, target)
    doc.check_permission("write")
    if not screenshots and not cint(confirm_without_screenshots):
        frappe.throw(_("Confirm that you want to record the response without a screenshot."))
    image_extensions = {"PNG": ".png", "JPEG": ".jpg", "GIF": ".gif", "WEBP": ".webp"}
    for screenshot in screenshots:
        raw = screenshot.read()
        try:
            with Image.open(BytesIO(raw)) as image:
                extension = image_extensions.get(image.format)
                if not extension:
                    frappe.throw(_("Choose PNG, JPEG, GIF or WebP screenshots."))
                image.verify()
        except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
            frappe.throw(_("A selected screenshot is not a valid image."))
        stem = PurePath(screenshot.filename or "screenshot").stem
        filename = re.sub(r"[^\w .-]", "_", stem)[:100].strip(" .") or "screenshot"
        frappe.get_doc({
            "doctype": "File", "file_name": filename + extension, "content": raw,
            "is_private": 1, "attached_to_doctype": TARGET, "attached_to_name": doc.name,
        }).insert(ignore_permissions=True)
    doc.status = "Responded"
    doc.save()
    return {"target": doc.name, "attachments": len(screenshots)}


def sync_latest_comment(doc, method=None):
    if doc.reference_doctype != TARGET or doc.comment_type != "Comment" or not doc.reference_name:
        return
    # Serialize competing timeline updates for the same target, then do a current read.
    campaign = frappe.db.get_value(TARGET, doc.reference_name, "campaign", for_update=True)
    if not campaign:
        return
    require_open(frappe.get_doc(CAMPAIGN, campaign))
    filters = {"reference_doctype": TARGET, "reference_name": doc.reference_name, "comment_type": "Comment"}
    if method == "on_trash":
        filters["name"] = ("!=", doc.name)
    newest = frappe.db.get_value("Comment", filters, ["content"], order_by="creation desc, name desc",
                                 as_dict=True, for_update=True)
    text = re.sub(r"\s+", " ", unescape(strip_html(newest.content or ""))).strip() if newest else ""
    frappe.db.set_value(TARGET, doc.reference_name, {"latest_comment": text[:140], "has_comment": int(bool(newest))},
                        update_modified=False)


def validate_target_file(doc, method=None):
    before = doc.get_doc_before_save()
    if before and before.attached_to_doctype == TARGET and (
        doc.attached_to_doctype != TARGET or doc.attached_to_name != before.attached_to_name
    ):
        frappe.throw(_("Campaign attachments cannot be moved to a different record."))
    if before and cint(before.is_private) and not cint(doc.is_private) and before.file_url and frappe.db.exists(
        "File", {"file_url": before.file_url, "attached_to_doctype": TARGET}
    ):
        frappe.throw(_("Campaign target attachments must be private site files."))
    if doc.attached_to_doctype == TARGET:
        if not cint(doc.is_private) or not (doc.file_url or "").startswith("/private/files/"):
            frappe.throw(_("Campaign target attachments must be private site files."))
        campaign = frappe.db.get_value(TARGET, doc.attached_to_name, "campaign") if doc.attached_to_name else None
        if campaign:
            require_open(frappe.get_doc(CAMPAIGN, campaign))
