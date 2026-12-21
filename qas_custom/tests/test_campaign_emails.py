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

    def test_template_save_rejects_unknown_variable_and_duplicate_is_untested(self):
        template = frappe.get_doc(campaign_emails.TEMPLATE, self.template)
        template.body = "{{ extra.typo }}"
        with self.assertRaises(frappe.ValidationError):
            template.save()
        frappe.clear_messages()
        self._tested()
        duplicate = frappe.copy_doc(template.reload()).insert()
        self.assertFalse(duplicate.tested_hash)
        self.assertFalse(duplicate.last_tested_on)
        self.assertFalse(duplicate.last_tested_to)

    def _tested(self, email_type="Promotional"):
        template = frappe.get_doc(campaign_emails.TEMPLATE, self.template)
        account = campaign_emails._account(self.account)
        frappe.db.set_value(campaign_emails.TEMPLATE, self.template, "tested_hash",
                            campaign_emails._test_hash(template, account, email_type))

    def _submit(self, row=None, email_type="Promotional", resend=0):
        row = row or self.row()
        with patch.object(campaign_emails, "_start_dispatch"):
            return api.send(
                self.campaign, "Initial", email_type, {"batch": "1"}, self.selection["templates"],
                [{"id": row["id"], "preview_hash": row["preview_hash"]}], resend,
            )

    def _record(self, status="Pending"):
        return frappe.get_doc(campaign_emails.EMAIL, {"campaign": self.campaign, "status": status})

    def _process(self, record):
        campaign = frappe.get_doc("QAS Campaign", record.campaign, for_update=True)
        return campaign_emails._queue_pending(campaign, record)

    def test_staging_blocks_test_send_batch_retry_and_dispatch(self):
        self._tested()
        row = self.row()
        staging = {"qas_environment": "staging", "qas_staging_allow_email": 0, "qas_allow_outbound_email": 0}
        reason = "Outbound email disabled for QAS staging environment"
        queues = frappe.db.count("Email Queue")
        with patch.dict(frappe.conf, staging):
            self.assertIn(reason, api.email_review(self.campaign, **self.selection)["problem"])
            with self.assertRaisesRegex(frappe.ValidationError, reason):
                api.send_test_email(self.campaign, self.selection, "preview@example.test")
            with self.assertRaisesRegex(frappe.ValidationError, reason):
                self._submit(row)
            self.assertFalse(frappe.db.exists(campaign_emails.EMAIL, {"campaign": self.campaign}))
            self.assertEqual(queues, frappe.db.count("Email Queue"))

        self._submit(row)
        record = self._record()
        with patch.dict(frappe.conf, staging), patch.object(frappe.db, "commit"):
            campaign_emails.process_outbox()
            self.assertEqual("Pending", record.reload().status)
            self.assertFalse(record.email_queue)

            frappe.db.set_value(campaign_emails.EMAIL, record.name, "status", "Failed")
            with self.assertRaisesRegex(frappe.ValidationError, reason):
                api.retry_failed_email(self.campaign, record.name)
            self.assertEqual("Failed", record.reload().status)
            self.assertEqual(queues, frappe.db.count("Email Queue"))

    def test_stale_previews_and_untested_template_or_account_are_rejected(self):
        self._tested()
        stale = self.row()
        api.edit_email_rows(self.campaign, self.selection, [stale["id"]], "greeting", "Abigail")
        with self.assertRaisesRegex(frappe.ValidationError, "changed"):
            self._submit(stale)
        template = frappe.get_doc(campaign_emails.TEMPLATE, self.template)
        template.subject = "Updated {{ parent_first_name }}"
        template.save()
        with self.assertRaisesRegex(frappe.ValidationError, "fresh test"):
            self._submit()
        self._tested()
        other = self.fixture("Email Account", "Alt SMTP", email_id="alt-smtp@example.test", enable_outgoing=1)
        api.select_email_account(self.campaign, other)
        with self.assertRaisesRegex(frappe.ValidationError, "fresh test"):
            self._submit()

    def test_duplicate_send_yamm_and_explicit_resend(self):
        self._tested()
        first_preview = self.row()
        self.assertEqual({"queued": 1}, self._submit(first_preview))
        with self.assertRaisesRegex(frappe.ValidationError, "eligible"):
            self._submit(first_preview)
        self.assertEqual(1, frappe.db.count(campaign_emails.EMAIL, {"campaign": self.campaign}))
        self.assertEqual({"cancelled": 1}, api.cancel_pending_emails(self.campaign))
        self.assertEqual(2, api.bulk_update([self.first], "sent", sent_note="YAMM")["updated"])
        self.assertIn("This family already received a campaign email.", self.row()["errors"])
        retry = api.email_review(self.campaign, **self.selection, resend=1)["rows"][0]
        self.assertFalse(retry["checked"])
        self.assertFalse(retry["errors"])
        self.assertEqual({"queued": 1}, self._submit(retry, resend=1))

    def test_pending_guard_and_queue_error_retry_with_original_entry(self):
        self._tested()
        self._submit()
        record = self._record()
        campaign = frappe.get_doc("QAS Campaign", self.campaign)
        campaign.status = "Closed"
        with self.assertRaisesRegex(frappe.ValidationError, "emails in progress"):
            campaign.save()
        frappe.clear_messages()
        self.assertTrue(self._process(record))
        record.reload()
        queue = record.email_queue
        frappe.db.set_value("Email Queue", queue, "status", "Error")
        campaign_emails._write_back(record)
        self.assertEqual("Not sent", frappe.db.get_value("QAS Campaign Target", self.first, "status"))
        self.assertEqual("Failed", record.reload().status)
        with patch.object(campaign_emails, "_start_dispatch"):
            self.assertTrue(api.retry_failed_email(self.campaign, record.name)["retried"])
        self.assertTrue(self._process(record.reload()))
        self.assertEqual(queue, record.reload().email_queue)
        self.assertEqual("Not Sent", frappe.db.get_value("Email Queue", queue, "status"))
        self.assertEqual(1, frappe.db.count("Email Queue", {"reference_doctype": campaign_emails.EMAIL,
                                                            "reference_name": record.name}))
        frappe.db.set_value("Parent", self.parent, "mass_email_unsubscribed", 1)
        frappe.db.set_value("QAS Campaign Target", self.first, "status", "Declined")
        frappe.db.set_value("QAS Campaign", self.campaign, "status", "Closed")
        frappe.db.set_value("Email Queue", queue, "status", "Sent")
        campaign_emails._write_back(record)
        status, sent_date = frappe.db.get_value("QAS Campaign Target", self.first, ["status", "sent_date"])
        self.assertEqual("Declined", status)
        self.assertTrue(sent_date)
        self.assertEqual("Sent", frappe.db.get_value("QAS Campaign Target", self.second, "status"))

    def test_promotional_opt_out_rechecked_and_non_promotional_can_send(self):
        self._tested()
        self._submit()
        record = self._record()
        frappe.db.set_value("Parent", self.other, "mass_email_unsubscribed", 1)
        self.assertFalse(self._process(record))
        self.assertEqual("Skipped", record.reload().status)
        self.assertFalse(record.dedupe_key)
        self.selection["email_type"] = "Non-promotional"
        self._tested("Non-promotional")
        row = self.row()
        self.assertFalse(row["errors"])
        self.assertTrue(row["unsubscribed"])
        self.assertNotIn("unsubscribe", row["preview"]["body_html"])
        self._submit(row, "Non-promotional")
        self.assertTrue(self._process(self._record()))

    def test_review_campaign_and_invalid_opted_out_addresses_are_blocked(self):
        frappe.db.set_value("QAS Campaign", self.campaign, "campaign_type", "Review")
        with self.assertRaisesRegex(frappe.ValidationError, "email type"):
            self._submit(self.row(), "Non-promotional")
        frappe.db.set_value("QAS Campaign", self.campaign, "campaign_type", "Other")
        frappe.db.set_value("Parent", self.parent, {"mass_email_unsubscribed": 1, "email": None, "linked_user": None})
        for email_type in campaign_emails.EMAIL_TYPES:
            self.selection["email_type"] = email_type
            self.assertIn("No valid parent email", self.row()["errors"])

    def test_disabled_account_does_not_fall_back_and_attempt_confirms_account(self):
        from frappe.email.doctype.email_account.email_account import EmailAccount

        default = self.fixture("Email Account", "Default", email_id="default@example.test",
                               enable_outgoing=1, default_outgoing=1)
        frappe.local.outgoing_email_account = {}
        self.assertEqual(default, EmailAccount.find_outgoing().name)
        self._tested()
        self._submit()
        record = self._record()
        self.assertTrue(self._process(record))
        self.assertEqual(self.account, frappe.db.get_value("Email Queue", record.reload().email_queue, "email_account"))
        frappe.db.set_value("Email Queue", record.email_queue, "status", "Error")
        campaign_emails._write_back(record)
        with patch.object(campaign_emails, "_start_dispatch"):
            api.retry_failed_email(self.campaign, record.name)
        frappe.db.set_value("Email Account", self.account, "enable_outgoing", 0)
        self.assertFalse(self._process(record.reload()))
        self.assertEqual("Failed", record.reload().status)
        self.assertEqual("Error", frappe.db.get_value("Email Queue", record.email_queue, "status"))

    def test_unsubscribe_get_and_post_are_idempotent_keep_responses(self):
        self._tested()
        self._submit()
        record = self._record()
        self.assertTrue(self._process(record))
        record.reload()
        frappe.db.set_value("QAS Campaign Target", self.second, "status", "Responded")
        with (
            patch.object(frappe.local, "request", frappe._dict(method="GET"), create=True),
            patch.object(campaign_emails, "get_csrf_token", return_value="fictional-token"),
            patch.object(frappe, "respond_as_web_page") as page,
        ):
            campaign_emails.unsubscribe_request(record.unsubscribe_token)
            self.assertIn('method="post"', page.call_args.args[1])
            self.assertFalse(frappe.db.get_value("Parent", self.parent, "mass_email_unsubscribed"))
            campaign_emails.unsubscribe_request(test=1)
            self.assertFalse(frappe.db.get_value("Parent", self.parent, "mass_email_unsubscribed"))
            frappe.local.request.method = "POST"
            campaign_emails.unsubscribe_request(record.unsubscribe_token)
            processed_at = record.reload().unsubscribed_at
            campaign_emails.unsubscribe_request(record.unsubscribe_token)
            self.assertEqual(processed_at, record.reload().unsubscribed_at)
        for parent in (self.parent, self.other):
            self.assertEqual(1, frappe.db.get_value("Parent", parent, "mass_email_unsubscribed"))
        self.assertEqual("Declined", frappe.db.get_value("QAS Campaign Target", self.first, "status"))
        self.assertEqual("Responded", frappe.db.get_value("QAS Campaign Target", self.second, "status"))
        api.set_family_subscription(self.first, unsubscribe=0)
        self.assertFalse(frappe.db.get_value("Parent", self.parent, "mass_email_unsubscribed"))
        self.assertEqual("Declined", frappe.db.get_value("QAS Campaign Target", self.first, "status"))

    def test_queue_limit_and_missing_delivery_result(self):
        self._tested()
        self._submit()
        record = self._record()
        self.assertTrue(self._process(record))
        for index in range(campaign_emails.MAX_IN_FLIGHT - 1):
            self.fixture("Email Queue", f"Queue {index}", status="Not Sent",
                         reference_doctype=campaign_emails.EMAIL, reference_name=f"Fixture {index}")
        self.assertEqual(0, campaign_emails._queue_capacity())
        record.reload()
        frappe.db.delete("Email Queue", {"name": record.email_queue})
        campaign_emails._write_back(record)
        self.assertEqual(campaign_emails.UNKNOWN_RESULT, record.reload().error)
        with self.assertRaisesRegex(frappe.ValidationError, "cannot be retried"):
            api.retry_failed_email(self.campaign, record.name)

    def test_formal_methods_require_administrator_role(self):
        for role in ("Teacher", "Guest"):
            with patch.object(frappe, "get_roles", return_value=[role]):
                for method in (api.send, api.email_delivery_status, api.cancel_pending_emails,
                               api.retry_failed_email, api.set_family_subscription):
                    with self.subTest(role=role, method=method.__name__), self.assertRaises(frappe.PermissionError):
                        method()
