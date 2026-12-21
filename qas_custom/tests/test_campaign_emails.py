"""Campaign delivery tests using fictional families on a dedicated site."""

from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase

from qas_custom.api import campaigns as api
from qas_custom.services import campaign_emails
from qas_custom.tests.test_campaigns import insert_fixture

from qas_custom.services.campaign_email_templates import first_word, join_children, preferred_name, render_template


class TestCampaignEmailTemplates(TestCase):
    def test_default_names(self):
        names = {
            "Abby abby": "Abby", "andre": "Andre", "Ava(Hanling) wang": "Ava",
            "果果 Celine silin": "Celine", "Ethan wan": "Ethan", "Mary-Jane Lee": "Mary-Jane",
            "O'Brien": "O'Brien", "JJ lee": "JJ", "张伟": "张伟", "ETHAN wan": "Ethan",
        }
        for original, expected in names.items():
            with self.subTest(original=original):
                self.assertEqual(expected, first_word(original))
        self.assertEqual("Abigail", preferred_name("Abby abby", "Abigail"))
        self.assertEqual("Abby", preferred_name("Abby abby", ""))
        self.assertEqual("Mia and Leo", join_children(["Mia", "Leo"], "English"))
        self.assertEqual("Mia, Leo and Sam", join_children(["Mia", "Leo", "Sam"], "English"))
        self.assertEqual("Mia、Leo 和 Sam", join_children(["Mia", "Leo", "Sam"], "Chinese"))

    def test_markdown_rendering_and_name_escaping(self):
        body = """Hi **{{ parent_first_name }}**,
1. First
2. Second

{% if child_count > 1 %}For {{ child_names }}{% endif %}

{{ review_link }}
Roger
Queensland Art School

<script>alert(1)</script>
[Unsafe](javascript:bad)
![Image](https://example.test/image)
"""
        subject, markup, plain, blanks = render_template("Hello {{ parent_first_name }}\n", body, {
            "parent_first_name": "A*_&<", "child_count": 2, "child_names": "Mia and Leo",
            "review_link": "https://example.test/review?one=1&two=2",
        })
        self.assertEqual("Hello A*_&<", subject)
        self.assertIn("<strong>A*_&amp;&lt;</strong>", markup)
        self.assertIn("<ol>", markup)
        self.assertIn("Roger<br", markup)
        self.assertIn('href="https://example.test/review?one=1&amp;two=2"', markup)
        self.assertIn("For Mia and Leo", markup)
        self.assertIn("A*_&<", plain)
        for forbidden in ("<script", "javascript:", "<img"):
            self.assertNotIn(forbidden, markup)
        self.assertFalse(blanks)

    def test_empty_outputs_are_named_and_can_have_a_default(self):
        _subject, _markup, _plain, blanks = render_template(
            "{{ parent_first_name | default('Family') }}", "{{ review_link }}",
            {"parent_first_name": "", "review_link": ""},
        )
        self.assertEqual(["review_link"], blanks)

    def test_template_validation_rejects_unknowns_and_unsafe_syntax(self):
        for source in ("{{ absent }}", "{{ extra.typo | default('safe') }}", "{{ frappe }}",
                       "{{ parent_first_name.__class__ }}", "{% if child_count %}"):
            with self.subTest(source=source), self.assertRaises(frappe.ValidationError):
                render_template("Hello", source, {})


class TestCampaignEmailDesk(FrappeTestCase):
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
        self.addCleanup(frappe.db.rollback)
        self.prefix = f"Email test {uuid4().hex[:10]}"
        self.email = f"{uuid4().hex}@example.test"
        self.parent = self.fixture("Parent", "First", parent_name="Abby abby", email=self.email.upper(), linked_user="abby@example.test", status="Active")
        self.other = self.fixture("Parent", "Second", parent_name="Zoe zee", email=self.email, linked_user="zoe@example.test", status="Active")
        self.campus = self.fixture("Campus", "Campus", google_review_url="https://example.test/review")
        self.account = self.fixture("Email Account", "SMTP", email_id=f"{uuid4().hex}@example.test", enable_outgoing=1)
        self.campaign = frappe.get_doc({
            "doctype": "QAS Campaign", "campaign_name": self.prefix, "campaign_type": "Other", "status": "Active",
        }).insert().name
        self.first = self.target(self.campaign, self.parent, "Ethan wan")
        self.second = self.target(self.campaign, self.other, "Mia lee", batch="2")
        self.template = self.make_template("English")
        self.chinese = self.make_template("Chinese")
        self.selection = {
            "batch": "1", "email_type": "Promotional", "templates": {"English": self.template, "Chinese": self.chinese},
        }
        api.select_email_account(self.campaign, self.account)

    def fixture(self, doctype, suffix, **kwargs):
        return insert_fixture(doctype, f"{self.prefix} {suffix}", **kwargs)

    def target(self, campaign, parent, name, *, batch="1"):
        student = self.fixture("Student", name, student_name=name, guardian=parent)
        return self.fixture(
            "QAS Campaign Target", f"{campaign} {name}", campaign=campaign, parent_record=parent,
            student=student, student_name=name, status="Not sent", campus=self.campus, batch=batch,
        )

    def make_template(self, language):
        return frappe.get_doc({
            "doctype": campaign_emails.TEMPLATE, "title": language, "campaign": self.campaign,
            "kind": "Initial", "language": language, "subject": "Hello {{ parent_first_name }}",
            "body": "For {{ child_names }}\n\n{{ review_link }}",
        }).insert().name

    def row(self):
        return api.email_review(self.campaign, **self.selection)["rows"][0]

    def test_shared_address_row_and_preferred_names_persist(self):
        result = api.email_review(self.campaign, **self.selection)
        self.assertEqual(1, len(result["rows"]))
        row = result["rows"][0]
        self.assertEqual("Abby", row["greeting"]["value"])
        self.assertEqual("Ethan and Mia", row["child_names"])
        self.assertEqual([self.first, self.second], row["targets"])
        original_modified = frappe.db.get_value("Parent", self.parent, "modified")
        original_customer = frappe.db.get_value("Parent", self.parent, "customer")
        api.edit_email_rows(self.campaign, self.selection, [row["id"]], "greeting", "Abigail")
        self.assertEqual("Hello Abigail", self.row()["preview"]["subject"])
        self.assertEqual(original_modified, frappe.db.get_value("Parent", self.parent, "modified"))
        self.assertEqual(original_customer, frappe.db.get_value("Parent", self.parent, "customer"))
        second_campaign = self.fixture("QAS Campaign", "Next", status="Active", campaign_type="Other")
        self.target(second_campaign, self.parent, "Another Child")
        other = api.email_review(second_campaign, batch="1")["rows"][0]
        self.assertEqual("Abigail", other["greeting"]["value"])
        api.edit_email_rows(self.campaign, self.selection, [row["id"]], "greeting", "")
        self.assertEqual("Abby", self.row()["greeting"]["value"])
        api.edit_email_rows(self.campaign, self.selection, [row["id"]], "language", "Chinese")
        self.assertEqual("Ethan 和 Mia", self.row()["child_names"])
        self.assertEqual("Chinese", frappe.db.get_value("QAS Campaign Target", self.second, "email_language"))

    def test_empty_values_and_missing_email_are_blocked(self):
        frappe.db.set_value("Campus", self.campus, "google_review_url", None)
        self.assertIn("Empty template values: review_link.", self.row()["errors"])
        self.assertFalse(self.row()["checked"])
        frappe.db.set_value("Parent", self.parent, {"email": None, "linked_user": None})
        self.assertIn("No valid parent email", self.row()["errors"])

    def test_immediate_test_updates_only_template_after_queue_sent(self):
        queue = Mock()
        queue.name = self.fixture("Email Queue", "Simulated test", status="Sent")
        with patch.object(campaign_emails, "_build_queue", return_value=queue) as build:
            result = api.send_test_email(self.campaign, self.selection, "preview@example.test")
        self.assertTrue(result["sent"])
        self.assertEqual("Not sent", frappe.db.get_value("QAS Campaign Target", self.first, "status"))
        self.assertFalse(frappe.db.exists(campaign_emails.EMAIL, {"campaign": self.campaign}))
        prepared = build.call_args.args[2]
        self.assertTrue(prepared["subject"].startswith("[TEST] "))
        self.assertIn("unsubscribe?test=1", prepared["body_html"])
        self.assertTrue(frappe.db.get_value(campaign_emails.TEMPLATE, self.template, "tested_hash"))

    def test_new_desk_methods_require_administrator_role(self):
        calls = (api.email_options, api.select_email_account, api.email_review, api.edit_email_rows, api.send_test_email)
        with patch.object(frappe, "get_roles", return_value=["Teacher"]):
            for method in calls:
                with self.subTest(method=method.__name__), self.assertRaises(frappe.PermissionError):
                    method(campaign=self.campaign)
