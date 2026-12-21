"""Run on the disposable MariaDB site used by the trial webhook tests."""

from unittest import TestCase, skipUnless

import frappe
from frappe.desk.query_report import run

from qas_custom.services.inquiry import convert_inquiry_to_full_term_core
from qas_custom.tests import test_trial_form_webhook as test_site
from qas_custom.tests.test_trial_form_webhook import (
	CAMPUS,
	DIRECT,
	DIRECT_SECRET,
	SESSION,
	SITE,
	TIMESLOT,
	TRIAL_DATE,
	direct_payload,
	send,
	site_connection,
)

REPORT = "QAS Stats 6 Channels"


@skipUnless(SITE, "Requires a disposable QAS integration site")
class TestQASStats6Channels(TestCase):
	def test_real_conversion_attendance_aggregation_and_report_permissions(self):
		with site_connection():
			if not frappe.conf.get("qas_inquiry_attribution_test_site"):
				raise RuntimeError("Use a disposable site explicitly configured for this test suite.")
			test_site.TestTrialFormWebhook._create_schedule()
			frappe.db.commit()
		payload = direct_payload(550)
		payload.update(gclid="", utm_source="google", utm_medium="organic", utm_campaign="gbp-post")
		response = send(SITE, DIRECT, payload, DIRECT_SECRET)
		self.assertEqual(response.status_code, 200, response.json.get("exception"))
		name = response.json["message"]["inquiry"]

		with site_connection():
			month = str(frappe.db.get_value("Inquiry", name, "creation"))[:7]
			booking_key = (month, CAMPUS, "Google Maps / GBP")
			attendance_key = (TRIAL_DATE.isoformat()[:7], CAMPUS, "Google Maps / GBP")
			attendance_id = frappe.db.get_value(
				"Class Attendance Entry", {"source_doctype": "Inquiry", "source_document": name}, "name"
			)
			frappe.db.set_value("Class Attendance Entry", attendance_id, "status", "Present")
			frappe.db.set_value("Inquiry", name, "status", "Completed")
			self.assertEqual(self._report()[booking_key], (1, 0, 0))
			self.assertEqual(self._report()[attendance_key], (0, 1, 0))

			enrollment = convert_inquiry_to_full_term_core(name, SESSION)["conversion"]["enrollment"]
			self.assertEqual(frappe.db.get_value("Enrollment", enrollment, "source_inquiry"), name)
			self.assertEqual(self._report()[booking_key], (1, 0, 1))
			# A second valid enrollment in a different month must not count.
			duplicate = frappe.get_doc(
				doctype="Enrollment", name="attribution-report-duplicate", source_inquiry=name,
				enrollment_type="Full-Term", weekly_timeslot=TIMESLOT, status="Active",
				creation="2099-05-01 09:00:00",
			)
			duplicate.db_insert()
			self.assertEqual(sum(row[2] for key, row in self._report().items() if key[2] == booking_key[2]), 1)
			frappe.db.set_value("Enrollment", enrollment, "status", "Cancelled")
			frappe.db.set_value("Enrollment", duplicate.name, "status", "Cancelled")
			self.assertEqual(self._report()[booking_key], (1, 0, 0))
			# A cancelled full-term enrollment counts once a class was attended.
			entries = frappe.get_all(
				"Class Attendance Entry", {"source_doctype": "Enrollment", "source_document": enrollment},
				pluck="name",
			)
			self.assertTrue(entries)
			frappe.db.set_value("Class Attendance Entry", entries[0], "status", "Late")
			self.assertEqual(self._report()[booking_key], (1, 0, 1))

			# School Admin has access to Term reports, subject to the report's role restriction.
			user = frappe.get_doc(
				doctype="User", email="attribution-report-test@example.com", first_name="Test Report Reader",
				send_welcome_email=0, roles=[{"role": "School Admin"}],
			).insert()
			frappe.set_user(user.name)
			self.assertTrue(frappe.has_permission("Term", "report"))
			with self.assertRaises(frappe.PermissionError):
				run(REPORT, ignore_prepared_report=True)

	def _report(self):
		report = run(REPORT, ignore_prepared_report=True)
		return {
			(row["month"], row["campus"], row["channel"]): (row["bookings"], row["attended"], row["enrolments"])
			for row in report["result"]
		}
