"""Campaign integration tests. Run on a dedicated site with fictional data."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

import frappe
from frappe.desk.listview import get_group_by_count
from frappe.tests.utils import FrappeTestCase
from frappe.utils import nowdate
from openpyxl import load_workbook
from PIL import Image
from werkzeug.datastructures import FileStorage

from qas_custom.api import campaigns as api
from qas_custom.services import campaigns
from qas_custom.services.campaigns import CAMPAIGN, TARGET
from qas_custom.services.school_admin import get_school_admin_me_data


def insert_fixture(doctype, name, **values):
    frappe.get_doc({"doctype": doctype, "name": name, **values}).db_insert()
    return name


class TestCampaigns(FrappeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.added_email_field = not frappe.get_meta("Parent").has_field("email")
        if cls.added_email_field:
            frappe.get_doc({
                "doctype": "Custom Field", "dt": "Parent", "fieldname": "email",
                "label": "Email", "fieldtype": "Data",
            }).insert()
            frappe.db.commit()

    @classmethod
    def tearDownClass(cls):
        frappe.db.rollback()
        if cls.added_email_field:
            frappe.delete_doc("Custom Field", "Parent-email")
            frappe.db.commit()
        super().tearDownClass()

    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        self.addCleanup(frappe.db.rollback)
        self.prefix = f"Campaign test {uuid4().hex[:10]}"
        self.mail = f"{uuid4().hex[:10]}@example.test"
        today = patch.object(campaigns, "nowdate", return_value="2082-12-22")
        today.start()
        self.addCleanup(today.stop)
        self.campus_a = self.fixture("Campus", "Indooroopilly")
        self.campus_b = self.fixture("Campus", "Second campus")
        self.course_a = self.fixture("Course", "Drawing")
        self.course_b = self.fixture("Course", "Painting")
        self.t3 = self.term("T3", "2082-07-01", "2082-09-30")
        self.t4 = self.term("T4", "2082-10-01", "2082-12-20")
        self.future = self.term("Future", "2083-01-07", "2083-03-20")
        self.parent = self.make_parent("Parent A", self.mail.upper())
        self.other_parent = self.make_parent("Parent B", self.mail.lower())
        self.alice = self.make_student("Alice", self.parent)
        self.ben = self.make_student("Ben", self.parent)
        self.cal = self.make_student("=Cal", self.other_parent)
        self.campaign = self.new_campaign()

    def fixture(self, doctype, suffix, **fields):
        return insert_fixture(doctype, f"{self.prefix} {suffix}", **fields)

    def term(self, suffix, start, end):
        return self.fixture("Term", suffix, start_date=start, end_date=end, status="Completed")

    def make_parent(self, suffix, email, status="Active", unsubscribed=0):
        return self.fixture("Parent", suffix, parent_name=suffix, email=email,
                            linked_user=f"{uuid4().hex}@example.test" if email else None,
                            status=status, mass_email_unsubscribed=unsubscribed)

    def make_student(self, suffix, parent=None):
        # Deliberately inactive at Student level. Eligibility comes from attendance.
        return self.fixture("Student", suffix, guardian=parent, student_name=suffix, status="Inactive")

    def slot(self, suffix, term, campus=None, course=None):
        return self.fixture("Weekly Timeslot", suffix, term=term, campus=campus or self.campus_a,
                            course=course or self.course_a)

    def session(self, suffix, slot, day, status="Scheduled"):
        return self.fixture("Course Sessions", suffix, weekly_timeslot=slot, session_date=day, status=status)

    def attendance(self, session, student, status="Present", enrollment_type="Full-Term"):
        return self.fixture("Class Attendance Entry", uuid4().hex, course_session=session,
                            student=student, status=status, enrollment_type=enrollment_type)

    def new_campaign(self, suffix="Review", **values):
        return frappe.get_doc({
            "doctype": CAMPAIGN, "campaign_name": f"{self.prefix} {suffix}", "campaign_type": "Review",
            "status": "Active", "action_label": "Review posted", "has_incentive": 1,
            "incentive_description": "Sketchbook", **values,
        }).insert()

    def add(self, student, campaign=None):
        result = api.add_student((campaign or self.campaign).name, student)
        return frappe.get_doc(TARGET, result["target"])

    def seed_roster(self):
        t3_slot = self.slot("T3 slot", self.t3, self.campus_b)
        t3_last = self.session("T3 last", t3_slot, "2082-09-30")
        self.attendance(t3_last, self.alice)
        self.attendance(t3_last, self.cal)
        t4_slot = self.slot("T4 slot", self.t4)
        t4_last = self.session("T4 last", t4_slot, "2082-12-20")
        self.attendance(t4_last, self.alice, status="Leave")
        self.attendance(t4_last, self.ben, status="Absent")
        return t4_last

    def test_end_roster_matches_attendance_and_last_non_cancelled_class(self):
        end = self.seed_roster()
        slot = frappe.db.get_value("Course Sessions", end, "weekly_timeslot")
        previous = self.session("t4 previous", slot, "2082-12-13")
        cancelled = self.session("t4 cancelled", slot, "2082-12-21", "Cancelled")
        cancelled_attendance = self.make_student("Cancelled attendance", self.parent)
        self.attendance(previous, self.cal)
        self.attendance(cancelled, self.cal)
        self.attendance(end, cancelled_attendance, "Cancelled")
        self.attendance(end, self.cal, enrollment_type="Trial")
        stale_slot = self.slot("Stale slot", self.t4)
        stale = self.session("Stale session", stale_slot, "2082-12-06")
        self.attendance(stale, self.cal)
        rows = campaigns.end_roster([self.t4])
        self.assertEqual({self.alice, self.ben}, {row.student for row in rows})
        with patch.object(frappe.db, "sql") as query:
            self.assertEqual([], campaigns.end_roster([]))
            query.assert_not_called()

    def test_union_reference_latest_campus_and_any_latest_course(self):
        self.seed_roster()
        extra_slot = self.slot("T4 Other", self.t4, self.campus_b, self.course_b)
        self.attendance(self.session("T4 Other Last", extra_slot, "2082-12-19"), self.alice)
        future_slot = self.slot("Future slot", self.future)
        self.attendance(self.session("Future last", future_slot, "2083-03-20"), self.cal)
        summary = api.preview_import(self.campaign.name, [self.t3, self.t4])
        self.assertEqual({self.t3: 2, self.t4: 2}, summary["per_term"])
        self.assertEqual(3, summary["to_add"])
        self.assertEqual(2, summary["current_students"])
        self.assertEqual(self.t4, summary["reference_term"])
        self.assertEqual([self.t4, self.t3], api.roster_options(self.campaign.name)["terms"][:2])
        filtered = api.preview_import(self.campaign.name, [self.t3, self.t4], [self.campus_a], [self.course_b], 1)
        self.assertEqual(1, filtered["to_add"])
        self.assertEqual({self.t3: 1, self.t4: 1}, filtered["per_term"])
        self.assertEqual(3, api.import_students(self.campaign.name, [self.t3, self.t4])["added"])
        alice = frappe.get_doc(TARGET, {"campaign": self.campaign.name, "student": self.alice})
        self.assertEqual(self.campus_a, alice.campus)
        self.assertEqual(self.t4, alice.latest_term)
        self.assertEqual(f"{self.t4}, {self.t3}", alice.selected_terms)
        self.assertIn(self.course_b, alice.courses_text)
        self.assertEqual(3, api.import_students(self.campaign.name, [self.t3, self.t4])["skipped"])

    def test_primary_class_date_tie_is_stable(self):
        first = self.slot("A", self.t4, self.campus_b)
        second = self.slot("Z", self.t4)
        for slot in (second, first):
            self.attendance(self.session(slot, slot, "2082-12-20"), self.alice)
        self.assertEqual(self.campus_b, self.add(self.alice).campus)

    def test_concurrent_target_keys_are_unique_in_the_database(self):
        frappe.db.rollback()
        site, sites_path = frappe.local.site, frappe.local.sites_path
        inserted, attempted, finished = Event(), Event(), Event()
        unique = uuid4().hex

        def connection(runner):
            frappe.init(site, sites_path=sites_path)
            frappe.connect()
            try:
                runner()
            finally:
                frappe.db.rollback()
                frappe.destroy()

        def winner():
            try:
                insert_fixture(TARGET, unique + "a", target_key=unique)
                inserted.set()
                self.assertTrue(attempted.wait(timeout=10))
                frappe.db.commit()
                self.assertTrue(finished.wait(timeout=10))
            finally:
                frappe.db.delete(TARGET, {"name": ("in", [unique + "a", unique + "b"])})
                frappe.db.commit()

        def duplicate():
            try:
                self.assertTrue(inserted.wait(timeout=10))
                attempted.set()
                with self.assertRaises(frappe.UniqueValidationError):
                    insert_fixture(TARGET, unique + "b", target_key=unique)
            finally:
                frappe.db.rollback()
                finished.set()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(connection, winner)
            second = pool.submit(connection, duplicate)
            first.result(timeout=25)
            second.result(timeout=25)

    def test_eligibility_live_and_shared_unsubscribe(self):
        end = self.seed_roster()
        inactive = self.make_parent("Inactive", "inactive@example.test", status="Inactive")
        missing_email = self.make_parent("Missing email", None)
        opted_out = self.make_parent("Opted out", "no-mail@example.test", unsubscribed=1)
        for name, parent in (("Inactive student", inactive), ("No email", missing_email),
                             ("Opted out student", opted_out), ("No parent", None)):
            self.attendance(end, self.make_student(name, parent))
        preview = api.preview_import(self.campaign.name, [self.t4])
        self.assertEqual({"inactive": 1, "invalid_email": 1, "no_parent": 1},
                         preview["exclusions"])
        self.assertEqual(1, preview["unsubscribed_emails"])
        self.assertEqual(3, api.import_students(self.campaign.name, [self.t4])["added"])
        target = frappe.get_doc(TARGET, {"campaign": self.campaign.name, "student": self.alice})
        # The opt-out is on a different Parent record with the same address.
        frappe.db.set_value("Parent", self.other_parent, "mass_email_unsubscribed", 1)
        self.assertEqual(0, api.preview_export(names=[target.name])["emails"])
        self.assertEqual(0, api.bulk_update([target.name], "sent")["updated"])
        self.assertEqual("Not sent", target.reload().status)
        target.status = "Sent"
        with self.assertRaisesRegex(frappe.ValidationError, "unsubscribed"):
            target.save()
        self.assertTrue(api.add_student(self.campaign.name, self.cal)["target"])

    def test_xlsx_merges_families_and_preserves_eligibility_and_plain_text(self):
        self.seed_roster()
        targets = [self.add(student) for student in (self.alice, self.ben, self.cal)]
        names = [target.name for target in targets]
        api.bulk_update(names[:1], "batch", "1")
        self.assertEqual(1, api.preview_export(names=names)["emails"])
        api.export_xlsx(campaign=self.campaign.name, batch="1")
        self.assertTrue(frappe.response.filename.endswith("_batch-1_2082-12-22.xlsx"))
        self.addCleanup(frappe.response.clear)
        book = load_workbook(BytesIO(frappe.response.filecontent), read_only=True)
        self.addCleanup(book.close)
        headers, row = list(book.active.values)
        self.assertEqual(("Parent name", "Email", "Children", "Campus", "Course", "Batch", "Currently enrolled"), headers)
        self.assertEqual(self.mail, row[1])
        self.assertEqual("'=Cal, Alice, Ben", row[2])
        self.assertEqual("Mixed", row[6])
        self.assertEqual(["Not sent"] * 3, [target.reload().status for target in targets])
        api.bulk_update(names[:1], "status", status="Declined")
        preview = api.preview_export(names=names)
        self.assertEqual(1, preview["emails"])
        self.assertEqual({"excluded_status": 1}, preview["exclusions"])

    def test_email_search_uses_the_live_address_of_campaign_parents(self):
        self.add(self.alice)
        self.add(self.cal)
        # A shared mailbox finds both parents, whatever the letter case.
        self.assertEqual([self.parent, self.other_parent], api.search_parents_by_email(f" {self.mail.upper()} "))
        self.assertEqual([self.parent, self.other_parent], api.search_parents_by_email(self.mail[:10]))

        changed = f"new_{uuid4().hex[:10]}@example.test"
        frappe.db.set_value("Parent", self.parent, "email", changed)
        self.assertEqual([self.other_parent], api.search_parents_by_email(self.mail))
        self.assertEqual([self.parent], api.search_parents_by_email(changed))
        # Typed characters are literal, not wildcards.
        self.assertEqual([], api.search_parents_by_email(changed.replace("new_", "new%")))

        login_only = self.make_parent("Login only", "x@example.test")
        frappe.db.set_value("Parent", login_only, "email", None)
        login = frappe.db.get_value("Parent", login_only, "linked_user")
        self.assertEqual([], api.search_parents_by_email(login))
        self.add(self.make_student("Dana", login_only))
        self.assertEqual([login_only], api.search_parents_by_email(login))
        for blank in (None, "", "  "):
            self.assertEqual([], api.search_parents_by_email(blank))

    def test_state_dates_history_and_action_label(self):
        target = self.add(self.alice)
        target.status = "Incentive delivered"
        target.save(ignore_version=False)
        self.assertEqual(date.fromisoformat(nowdate()), target.reload().incentive_delivered_date)
        self.assertEqual("Administrator", target.incentive_delivered_by)
        self.assertFalse(target.sent_date)
        target.status = "Responded"
        target.responded_date = "2026-01-10"
        target.save(ignore_version=False)
        self.assertEqual(date(2026, 1, 10), target.reload().responded_date)
        self.assertEqual("Review posted", target.status_label)
        self.assertFalse(target.incentive_delivered_date)
        self.assertFalse(target.incentive_delivered_by)
        versions = frappe.get_all("Version", filters={"ref_doctype": TARGET, "docname": target.name}, pluck="data")
        self.assertTrue(any("incentive_delivered_date" in data for data in versions))
        target.status = "Declined"
        target.save()
        self.assertEqual(date(2026, 1, 10), target.reload().responded_date)
        target.status = "Responded"
        target.save()
        self.campaign.action_label = "Response received"
        self.campaign.save()
        self.assertEqual("Response received", target.reload().status_label)

    def test_overview_counts_every_status_per_campaign(self):
        other = self.new_campaign("Other", status="Draft")
        self.add(self.alice)
        ben = self.add(self.ben)
        self.add(self.cal, other)
        api.bulk_update([ben.name], "sent", include_siblings=0)
        rows = {row["name"]: row for row in api.overview()}
        row = rows[self.campaign.name]
        self.assertEqual(2, row["total"])
        self.assertEqual(list(campaigns.STEPS + campaigns.EXCLUDED_STATUSES), [item["status"] for item in row["counts"]])
        self.assertEqual({"Not sent": 1, "Sent": 1},
                         {item["status"]: item["count"] for item in row["counts"] if item["count"]})
        self.assertEqual(1, rows[other.name]["total"])
        names = [row["name"] for row in api.overview()]
        self.assertLess(names.index(self.campaign.name), names.index(other.name))
        self.assertEqual([other.name], [row["name"] for row in api.overview(other.name)])

    def test_batch_actions_keep_sibling_statuses_independent_and_use_group_by(self):
        self.seed_roster()
        alice, ben = self.add(self.alice), self.add(self.ben)
        result = api.selection_summary([alice.name], "batch")
        self.assertEqual((1, 1, 1), (result["students"], result["emails"], result["siblings"]))
        self.assertEqual(2, api.bulk_update([alice.name], "batch", "1")["updated"])
        self.assertEqual("1", ben.reload().batch)
        api.bulk_update([alice.name], "status", status="Responded")
        self.assertEqual("Not sent", ben.reload().status)
        result = api.bulk_update([alice.name], "sent")
        self.assertEqual((1, 1), (result["updated"], result["already_sent"]))
        self.assertEqual("Responded", alice.reload().status)
        self.assertEqual("Sent", ben.reload().status)
        self.assertEqual(date.fromisoformat(campaigns.nowdate()), ben.sent_date)
        grouped = get_group_by_count(TARGET, frappe.as_json([
            [TARGET, "campaign", "=", self.campaign.name], [TARGET, "campus", "=", self.campus_a],
            [TARGET, "batch", "=", "1"],
        ]), "status")
        self.assertEqual({"Responded", "Sent"}, {item["name"] for item in grouped})

    def test_external_sent_date_note_and_in_flight_skip(self):
        self.seed_roster()
        target = self.add(self.alice)
        sibling = self.add(self.ben)
        email_name = self.fixture(
            "QAS Campaign Email", "In progress", campaign=self.campaign.name, status="Pending",
            email=self.mail,
        )
        frappe.db.set_value(TARGET, sibling.name, "last_email", email_name)
        result = api.bulk_update([target.name], "sent", sent_date="2082-12-20", sent_note="YAMM")
        self.assertEqual(0, result["updated"])
        self.assertEqual(["sending", "sending"], [item["reason"] for item in result["skipped"]])
        frappe.db.set_value("QAS Campaign Email", email_name, "status", "Cancelled")
        self.assertEqual(2, api.bulk_update(
            [target.name], "sent", sent_date="2082-12-20", sent_note="YAMM",
        )["updated"])
        self.assertEqual(("2082-12-20", "YAMM"), (str(target.reload().sent_date), target.sent_note))
        self.assertEqual(0, api.bulk_update([target.name], "sent", sent_note="Other")["updated"])
        self.assertEqual(2, api.bulk_update(
            [target.name], "sent", sent_date="2082-12-21", sent_note="Corrected", update_already_sent=1,
        )["updated"])
        self.assertEqual(("2082-12-21", "Corrected"), (str(sibling.reload().sent_date), sibling.sent_note))
        with self.assertRaisesRegex(frappe.ValidationError, "later than today"):
            api.bulk_update([target.name], "sent", sent_date="2082-12-23", update_already_sent=1)
        target.reload().status = "Responded"
        target.save()
        api.bulk_update([target.name], "sent", sent_note="New", update_already_sent=1)
        self.assertEqual("Corrected", target.reload().sent_note)

    def test_blank_sent_note_preserves_each_already_sent_siblings_note(self):
        self.seed_roster()
        target = self.add(self.alice)
        sibling = self.add(self.ben)
        api.bulk_update([target.name], "sent", include_siblings=0, sent_note="YAMM")
        api.bulk_update([sibling.name], "sent", include_siblings=0, sent_note="Manual follow-up")
        result = api.bulk_update(
            [target.name], "sent", sent_date="2082-12-20", sent_note="  ", update_already_sent=1,
        )
        self.assertEqual(2, result["updated"])
        self.assertEqual(("2082-12-20", "YAMM"), (str(target.reload().sent_date), target.sent_note))
        self.assertEqual(("2082-12-20", "Manual follow-up"), (str(sibling.reload().sent_date), sibling.sent_note))

    def test_comment_lifecycle_and_sibling_context(self):
        alice, ben = self.add(self.alice), self.add(self.ben)
        original_modified = ben.modified
        first = ben.add_comment("Comment", "<p>First &amp; note</p>")
        second = ben.add_comment("Comment", "<b>New</b> " + "x" * 150)
        self.assertTrue(ben.reload().has_comment)
        self.assertEqual(140, len(ben.latest_comment))
        second.content = "<p>Edited</p>"
        second.save()
        self.assertEqual("Edited", ben.reload().latest_comment)
        context = api.target_context(alice.name)
        self.assertEqual("Edited", context["siblings"][0]["latest_comment"])
        second.delete()
        self.assertEqual("First & note", ben.reload().latest_comment)
        first.delete()
        self.assertFalse(ben.reload().has_comment)
        self.assertEqual(original_modified, ben.modified)

    def test_record_response_creates_private_screenshots_and_public_is_rejected(self):
        target = self.add(self.alice)
        files = []
        for color in ("red", "blue"):
            image = BytesIO()
            Image.new("RGB", (2, 2), color).save(image, format="PNG")
            image.seek(0)
            files.append(FileStorage(image, f"{self.prefix}-{color}.png"))
        result = campaigns.record_response(target.name, files)
        self.assertEqual(2, result["attachments"])
        self.assertEqual("Review posted", target.reload().status_label)
        attachments = frappe.get_all("File", filters={"attached_to_doctype": TARGET, "attached_to_name": target.name},
                                     fields=["name", "file_url", "is_private"])
        self.assertEqual(2, len(attachments))
        for attachment in attachments:
            self.assertTrue(attachment.file_url.startswith("/private/files/"))
            self.assertEqual(1, attachment.is_private)
            file = frappe.get_doc("File", attachment.name)
            self.assertTrue(Path(file.get_full_path()).is_file())
            file.is_private = 0
            with self.assertRaisesRegex(frappe.ValidationError, "private site files"):
                file.save()
            self.assertTrue(Path(file.get_full_path()).is_file())
        with self.assertRaisesRegex(frappe.ValidationError, "private site files"):
            frappe.get_doc({
                "doctype": "File", "file_url": "https://example.test/not-a-real-file.png",
                "attached_to_doctype": TARGET, "attached_to_name": target.name, "is_private": 0,
            }).insert()

    def test_roles_on_every_api_and_doctype(self):
        denied_roles = ("Teacher", "Campus Admin", "Parent")
        endpoints = (
            api.overview, api.roster_options, api.preview_import, api.import_students, api.search_students,
            api.search_parents_by_email, api.add_student,
            api.target_context, api.selection_summary, api.bulk_update, api.batch_options, api.preview_export,
            api.export_xlsx, api.record_response,
        )
        alice = self.add(self.alice)
        for role in denied_roles:
            email = self.user(role)
            frappe.set_user(email)
            try:
                for endpoint in endpoints:
                    with self.subTest(role=role, endpoint=endpoint.__name__), self.assertRaises(frappe.PermissionError):
                        endpoint()
                self.assertFalse(campaigns.can_view())
                self.assertFalse(frappe.has_permission(CAMPAIGN, "read", self.campaign))
                self.assertFalse(frappe.has_permission(TARGET, "read", alice))
            finally:
                frappe.set_user("Administrator")

        school_admin = self.user("School Admin")
        frappe.set_user(school_admin)
        self.assertTrue(get_school_admin_me_data()["can_view_campaigns"])
        self.assertEqual(1, api.overview(self.campaign.name)[0]["total"])
        self.assertFalse(frappe.has_permission("Student", "read"))
        self.assertFalse(frappe.has_permission("Parent", "read"))
        for permission in ("export", "import", "share", "email"):
            self.assertFalse(frappe.has_permission(TARGET, permission, alice))
        self.assertIn(self.alice, {row["student"] for row in api.search_students(self.campaign.name, "Alice")})
        self.assertEqual([self.parent], api.search_parents_by_email(self.mail))
        ben = self.add(self.ben)
        api.bulk_update([ben.name], "sent", include_siblings=0)
        api.record_response(ben.name, confirm_without_screenshots=1)
        api.bulk_update([ben.name], "status", status="Incentive delivered")
        self.assertEqual(school_admin, ben.reload().incentive_delivered_by)

    def user(self, role):
        if not frappe.db.exists("Role", role):
            frappe.get_doc({"doctype": "Role", "role_name": role}).insert()
        email = f"{uuid4().hex}@example.test"
        frappe.get_doc({
            "doctype": "User", "email": email, "first_name": "Campaign tester",
            "send_welcome_email": 0, "roles": [{"role": role}],
        }).insert()
        return email

    def test_campaign_boundaries_and_referral_without_incentive(self):
        self.seed_roster()
        referral = self.new_campaign("Referral", campaign_type="Referral", has_incentive=0)
        api.import_students(referral.name, [self.t3, self.t4])
        target = frappe.get_doc(TARGET, {"campaign": referral.name, "student": self.alice})
        api.bulk_update([target.name], "sent")
        api.record_response(target.name, confirm_without_screenshots=1)
        self.assertEqual("Responded", target.reload().status)
        target.status = "Incentive ready"
        with self.assertRaisesRegex(frappe.ValidationError, "tick Has Incentive"):
            target.save()
        target.reload()
        with self.assertRaises(frappe.ValidationError):
            api.bulk_update([target.name], "status", status="Incentive ready")
        with self.assertRaises(frappe.ValidationError):
            target.delete()
        referral.target_unit = "Family"
        with self.assertRaises(frappe.ValidationError):
            referral.save()
        referral.reload()
        referral.status = "Closed"
        referral.save()
        self.assertEqual(1, api.preview_export(names=[target.name])["emails"])
        with self.assertRaises(frappe.ValidationError):
            api.bulk_update([target.name], "batch", batch="1")
        family = self.new_campaign("Family", target_unit="Family")
        with self.assertRaisesRegex(frappe.ValidationError, "version 2"):
            api.preview_import(family.name, [self.t4])
