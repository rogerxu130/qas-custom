"""End-to-end Workshop website registration on a real test site.

Runs only with a connected site that has ERPNext (``bench --site <test site>
run-tests --module qas_custom.tests.test_workshop_registration_site``). Every
test runs in one database transaction that is rolled back afterwards; commits
made by the code under test are suppressed so nothing is left on the site.

The fixtures recreate the January 2027 Holiday Camp from the requirement:
five single days (Mon–Fri, $200, early bird $170 until 2027-01-01), a 5-day oil
painting program ($800, age 9+, capacity 40) and the full-week bundle (20%).
"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import flt


SECRET = "workshop-site-test-secret"
DAY_TITLES = [
	"Anime Ita Bag & Badges",
	"Clay Charms & Pet Keychains",
	"Anime Capsule Toy Art",
	"Anime Cushion Design",
	"Acrylic Anime Art Disc",
]


def _site_ready():
	return bool(getattr(frappe.local, "site", None)) and frappe.db and frappe.db.exists("DocType", "Sales Invoice") \
		and frappe.db.exists("DocType", "Workshop Bundle Discount") and frappe.db.get_value("Company", {}, "name")


@unittest.skipUnless(_site_ready(), "Needs a migrated test site with ERPNext and a Company.")
class TestWorkshopRegistrationSite(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()
		commit = patch.object(frappe.db, "commit", lambda *args, **kwargs: None)
		commit.start()
		self.addCleanup(commit.stop)
		self.addCleanup(frappe.db.rollback)
		previous = frappe.local.conf.get("qas_inquiry_webhook_secret")
		frappe.local.conf["qas_inquiry_webhook_secret"] = SECRET
		self.addCleanup(lambda: frappe.local.conf.__setitem__("qas_inquiry_webhook_secret", previous))
		self.seq = 0
		self.tag = frappe.generate_hash(length=6)
		self._fixtures()

	# Fixtures

	def _fixtures(self):
		if not frappe.db.exists("Item", "Workshop Fee"):
			frappe.get_doc({
				"doctype": "Item", "item_code": "Workshop Fee", "item_name": "Workshop Fee",
				"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "All Item Groups",
				"stock_uom": "Nos", "is_stock_item": 0,
			}).insert(ignore_permissions=True)
		# ERPNext's before_tests hook resets these defaults to the root groups;
		# production families use a leaf group (rolled back with the test).
		leaf_group = frappe.db.get_value("Customer Group", {"is_group": 0}, "name")
		leaf_territory = frappe.db.get_value("Territory", {"is_group": 0}, "name")
		for key, value in (("customer_group", leaf_group), ("territory", leaf_territory)):
			if value:
				frappe.db.set_default(key, value)
				frappe.db.set_single_value("Selling Settings", key, value)
		frappe.clear_cache()
		self.campus = f"UMG {self.tag}"
		frappe.get_doc({"doctype": "Campus", "campus_name": self.campus, "status": "Active"}).insert(ignore_permissions=True)
		self.days = [
			self._offering(title, [(11 + index, "09:30", "16:00")], price=200, early=170, deadline="2027-01-01")
			for index, title in enumerate(DAY_TITLES)
		]
		self.oil = self._offering(
			"5-Day Oil Painting Program", [(day, "09:30", "16:00") for day in range(11, 16)],
			price=800, minimum_age=9, capacity=40,
		)
		self.bundle = frappe.get_doc({
			"doctype": "Workshop Bundle Discount",
			"title": f"Jan 2027 Holiday Camp – all 5 days {self.tag}",
			"status": "Active",
			"offerings": [{"workshop_offering": name} for name in self.days],
			"discount_type": "Percentage",
			"discount_value": 20,
			"combine_with_early_bird": 0,
			"invoice_description": "Full week discount – 20% off all 5 workshops",
		}).insert(ignore_permissions=True)

	def _offering(self, title, sessions, *, price, early=0, deadline=None, minimum_age=5, maximum_age=18, capacity=0, status="Open"):
		doc = frappe.get_doc({
			"doctype": "Workshop Offering", "title": f"{title} {self.tag}", "workshop_category": "Holiday Camp",
			"participation_mode": "Individual", "class_language": "English", "campus": self.campus,
			"status": "Draft", "minimum_age": minimum_age, "maximum_age": maximum_age, "standard_price": price,
			"early_bird_price": early, "early_bird_deadline": deadline, "capacity": capacity,
		}).insert(ignore_permissions=True)
		for day, start, end in sessions:
			frappe.get_doc({
				"doctype": "Workshop Session", "workshop_offering": doc.name, "session_date": f"2027-01-{day:02d}",
				"start_time": start, "end_time": end, "status": "Scheduled",
			}).insert(ignore_permissions=True)
		doc.reload()
		doc.status = status
		doc.save(ignore_permissions=True)
		return doc.name

	def _family(self, *, child="Lily Chen", dob="2017-03-02"):
		from qas_custom.services.inquiry import _resolve_parent

		email = f"family-{self.tag}-{frappe.generate_hash(length=4)}@example.com"
		parent = _resolve_parent({"email": email, "parent_name": "Amy Chen", "phone": "0400000000"}, "Workshop Registration")
		student = self._child(parent, child, dob) if child else None
		return email, parent, student

	def _child(self, parent, name, dob=None):
		return frappe.get_doc({
			"doctype": "Student", "student_name": name, "guardian": parent, "date_of_birth": dob, "status": "Active",
		}).insert(ignore_permissions=True).name

	def _submit(self, email, offerings, *, student="Lily Chen", age=9, dob=None, submitted_at="2026-12-15T10:00:00+10:00",
			key=None, secret=SECRET, notes=None):
		"""New forms send ``student_age``; pass ``age=None, dob=...`` for an old form."""
		from qas_custom.services.workshop_website_registration import create_registration

		self.seq += 1
		payload = {
			"external_submission_id": key or f"qas-website:workshop:test:{self.tag}:{self.seq}",
			"parent_name": "Amy Chen", "email": email, "phone": "0400000000",
			"student_name": student, "offerings": offerings,
			"submitted_at": submitted_at, "notes": notes, "webhook_token": secret,
		}
		if age is not None:
			payload["student_age"] = age
		if dob is not None:
			payload["date_of_birth"] = dob
		return create_registration(payload)

	def _notes(self, inquiry):
		return frappe.get_all("Inquiry Note", filters={"inquiry": inquiry}, pluck="note")

	def _assert_nothing_enrolled(self, result, parent=None):
		self.assertEqual(frappe.db.count("Workshop Enrollment", {"workshop_offering": ["in", self.days + [self.oil]]}), 0)
		self.assertFalse(frappe.db.get_value("Inquiry", result["inquiry"], "converted_invoice"))
		if parent:
			self.assertFalse(frappe.db.exists("Sales Invoice", {"docstatus": 0, "customer": frappe.db.get_value("Parent", parent, "customer")}))

	# Assertions

	def _invoice(self, result):
		self.assertEqual(result["status"], "enrolled", result)
		invoice = frappe.get_doc("Sales Invoice", result["invoice"])
		self.assertEqual(invoice.docstatus, 0)
		self.assertEqual(flt(invoice.grand_total), flt(result["invoice_total"]))
		return invoice

	def _adjustments(self, invoice):
		return [flt(row.tax_amount) for row in invoice.taxes if row.get("qas_is_invoice_adjustment")]

	def _assert_review(self, result, text):
		self.assertEqual(result["status"], "needs_review", result)
		self.assertIn(text, result["review_reason"])
		inquiry = frappe.get_doc("Inquiry", result["inquiry"])
		self.assertEqual(inquiry.status, "Needs Review")
		self.assertFalse(inquiry.converted_invoice)
		return inquiry

	# Requirement section 7 scenarios

	def test_01_existing_family_two_days_in_december_is_early_bird(self):
		email, parent, student = self._family()
		result = self._submit(email, self.days[:2])
		invoice = self._invoice(result)

		self.assertEqual(flt(invoice.total), 400)
		self.assertEqual(self._adjustments(invoice), [-30, -30])
		self.assertEqual(flt(invoice.grand_total), 340)
		self.assertEqual(invoice.qas_invoice_type, "Workshop")
		self.assertEqual(len(result["workshop_enrollments"]), 2)
		for name in result["workshop_enrollments"]:
			enrollment = frappe.get_doc("Workshop Enrollment", name)
			self.assertEqual((enrollment.status, enrollment.student, enrollment.parent), ("Active", student, parent))
			self.assertEqual(frappe.db.count("Workshop Attendance", {"workshop_enrollment": name}), 1)
		inquiry = frappe.get_doc("Inquiry", result["inquiry"])
		self.assertEqual((inquiry.inquiry_type, inquiry.status, inquiry.converted_invoice),
			("Workshop Registration", "Converted", invoice.name))
		self.assertIn("Early bird", invoice.billing_note)

	def test_02_two_days_on_2_january_have_no_early_bird(self):
		email, _parent, _student = self._family()
		invoice = self._invoice(self._submit(email, self.days[:2], submitted_at="2027-01-02T09:00:00+10:00"))
		self.assertEqual(self._adjustments(invoice), [])
		self.assertEqual(flt(invoice.grand_total), 400)

	def test_02b_deadline_uses_brisbane_date(self):
		email, _parent, _student = self._family()
		invoice = self._invoice(self._submit(email, self.days[:1], submitted_at="2026-12-31T15:30:00Z"))
		self.assertEqual(flt(invoice.grand_total), 170)

	def test_03_all_five_days_get_full_week_discount_only(self):
		email, _parent, _student = self._family()
		result = self._submit(email, self.days)
		invoice = self._invoice(result)

		self.assertEqual(flt(invoice.total), 1000)
		self.assertEqual(self._adjustments(invoice), [-200])
		self.assertEqual(flt(invoice.grand_total), 800)
		self.assertEqual(invoice.taxes[0].description, "Full week discount – 20% off all 5 workshops")
		self.assertIn(self.bundle.name, invoice.billing_note)
		recorded = json.loads(frappe.db.get_value("Inquiry", result["inquiry"], "workshop_registration_result"))
		self.assertEqual(recorded["applied_bundles"], [self.bundle.name])

	def test_04_four_days_get_early_bird(self):
		email, _parent, _student = self._family()
		invoice = self._invoice(self._submit(email, self.days[:4]))
		self.assertEqual(flt(invoice.grand_total), 680)

	def test_05_oil_painting_has_five_attendance_days_and_no_early_bird(self):
		email, _parent, _student = self._family()
		result = self._submit(email, [self.oil])
		invoice = self._invoice(result)
		self.assertEqual(flt(invoice.grand_total), 800)
		self.assertEqual(frappe.db.count("Workshop Attendance", {"workshop_enrollment": result["workshop_enrollments"][0]}), 5)

	def test_06_new_family_needs_review_and_creates_no_records(self):
		email = f"new-{self.tag}@example.com"
		students = frappe.db.count("Student")
		parents = frappe.db.count("Parent")
		customers = frappe.db.count("Customer")
		result = self._submit(email, self.days[:1], student="Noah Smith", age=10)
		self._assert_review(result, f"No existing family for {email}. New family — please create manually.")
		self.assertFalse(frappe.db.exists("User", email))
		self.assertEqual((frappe.db.count("Student"), frappe.db.count("Parent"), frappe.db.count("Customer")),
			(students, parents, customers))
		self._assert_nothing_enrolled(result)
		self.assertIn("Parent entered student age 10.", self._notes(result["inquiry"]))

	def test_07_existing_family_new_child_needs_review_and_creates_no_student(self):
		email, parent, _student = self._family()
		result = self._submit(email, self.days[:1], student="Max Chen", age=12)
		self._assert_review(result, f'No existing student named "Max Chen" in family {parent}. New student — please create manually.')
		self.assertEqual(frappe.db.count("Student", {"guardian": parent}), 1)
		self._assert_nothing_enrolled(result, parent)

	def test_08_old_form_with_date_of_birth_still_enrolls(self):
		email, parent, student = self._family()
		result = self._submit(email, self.days[:1], age=None, dob="2017-03-02")
		self.assertEqual(flt(self._invoice(result).grand_total), 170)
		inquiry = frappe.get_doc("Inquiry", result["inquiry"])
		self.assertEqual((inquiry.student, str(inquiry.submitted_student_dob)), (student, "2017-03-02"))
		self.assertIn("Parent entered date of birth 2017-03-02.", self._notes(result["inquiry"]))

	def test_08b_new_form_with_age_enrolls_and_records_the_age(self):
		email, parent, student = self._family()
		result = self._submit(email, self.days[:1], age="9")
		invoice = self._invoice(result)
		self.assertEqual((flt(invoice.grand_total), invoice.docstatus), (170, 0))
		inquiry = frappe.get_doc("Inquiry", result["inquiry"])
		self.assertEqual((inquiry.status, inquiry.parent, inquiry.student), ("Converted", parent, student))
		self.assertFalse(inquiry.submitted_student_dob)
		self.assertIn("Parent entered student age 9.", self._notes(result["inquiry"]))
		self.assertEqual(json.loads(inquiry.raw_webhook_payload)["student_age"], "9")

	def test_08c_two_children_with_the_same_name_need_review(self):
		email, parent, _student = self._family()
		self._child(parent, "Lily Chen", "2019-09-09")
		result = self._submit(email, self.days[:1])
		self._assert_review(result, f'More than one student named "Lily Chen" in family {parent}.')
		self._assert_nothing_enrolled(result, parent)

	def test_08d_missing_invalid_or_out_of_range_age_needs_review(self):
		email, parent, _student = self._family()
		for age, reason in ((None, "Student age is missing or invalid."), ("eight", "Student age is missing or invalid."),
				("0", "Student age 0 is outside the accepted range 1–25."), (30, "Student age 30 is outside the accepted range 1–25.")):
			with self.subTest(age=age):
				result = self._submit(email, self.days[:1], age=age)
				self._assert_review(result, reason)
				self._assert_nothing_enrolled(result, parent)

	def test_09_email_matching_two_families_needs_review(self):
		email, parent, _student = self._family()
		other_email, other_parent, _ = self._family(child=None)
		customer = frappe.db.get_value("Parent", other_parent, "customer")
		frappe.db.set_value("Customer", customer, "email_id", email)
		result = self._submit(email, self.days[:1])
		self._assert_review(result, "Email matches 2 families")
		self.assertEqual(frappe.db.count("Workshop Enrollment", {"parent": ["in", [parent, other_parent]]}), 0)

	def test_10_system_birth_date_decides_age_over_typed_age(self):
		email, parent, _student = self._family(child="Ella Chen", dob="2019-06-01")
		result = self._submit(email, [self.oil], student="Ella Chen", age=12)
		self._assert_review(result, "Age 7 is below minimum 9 for 5-Day Oil Painting Program")
		self._assert_nothing_enrolled(result, parent)

	def test_10b_typed_age_decides_when_system_has_no_birth_date(self):
		email, parent, _student = self._family(child=f"Ella {self.tag}", dob=None)
		young = self._submit(email, [self.oil], student=f"Ella {self.tag}", age=7)
		self._assert_review(young, "Age 7 is below minimum 9 for 5-Day Oil Painting Program")
		self._assert_nothing_enrolled(young, parent)
		self.assertEqual(flt(self._invoice(self._submit(email, [self.oil], student=f"Ella {self.tag}", age=10)).grand_total), 800)

	def test_11_repeated_submission_returns_first_result(self):
		email, parent, _student = self._family()
		first = self._submit(email, self.days[:2], key=f"repeat-{self.tag}")
		second = self._submit(email, self.days[:2], key=f"repeat-{self.tag}")

		self.assertTrue(second["duplicate"])
		self.assertEqual((second["inquiry"], second["invoice"], second["invoice_total"]),
			(first["inquiry"], first["invoice"], first["invoice_total"]))
		self.assertEqual(frappe.db.count("Workshop Enrollment", {"parent": parent}), 2)
		self.assertEqual(frappe.db.count("Inquiry", {"external_submission_id": f"repeat-{self.tag}"}), 1)

	def test_12_wrong_or_missing_secret_creates_nothing(self):
		email, _parent, _student = self._family()
		before = frappe.db.count("Inquiry")
		for secret in ("wrong", ""):
			with self.assertRaises(frappe.PermissionError):
				self._submit(email, self.days[:1], secret=secret)
		self.assertEqual(frappe.db.count("Inquiry"), before)

	def test_13_duplicate_offering_is_skipped_and_all_duplicates_need_review(self):
		email, parent, _student = self._family()
		self._invoice(self._submit(email, self.days[:1]))
		partial = self._submit(email, self.days[:2])
		self._invoice(partial)
		self.assertEqual(len(partial["workshop_enrollments"]), 1)
		self.assertEqual(frappe.db.count("Workshop Enrollment", {"parent": parent, "workshop_offering": self.days[0]}), 1)
		self._assert_review(self._submit(email, self.days[:2]), "already registered for every selected Workshop")

	def test_14_closed_or_full_offering_needs_review(self):
		email, _parent, _student = self._family()
		frappe.db.set_value("Workshop Offering", self.days[0], "status", "Closed")
		self._assert_review(self._submit(email, self.days[:1]), "is Closed, not Open")
		frappe.db.set_value("Workshop Offering", self.oil, "capacity", 1)
		other_email, _other_parent, _ = self._family(child="Kai Lee", dob="2015-02-02")
		self._invoice(self._submit(other_email, [self.oil], student="Kai Lee"))
		self._assert_review(self._submit(email, [self.oil]), "is full (capacity 1)")

	def test_15_failure_while_invoicing_rolls_back_every_record(self):
		email, parent, _student = self._family()
		with patch("qas_custom.services.workshops._workshop_invoice_item",
				side_effect=frappe.ValidationError("Workshop invoice item is not configured.")):
			result = self._submit(email, self.days[:2])
		self._assert_review(result, "Automatic registration failed: Workshop invoice item is not configured.")
		self._assert_nothing_enrolled(result, parent)

	def test_16_unknown_offering_id_is_named(self):
		email, _parent, _student = self._family()
		self._assert_review(self._submit(email, ["WSO-2099-99999", self.days[0]]), 'Workshop Offering "WSO-2099-99999" was not found.')

	def test_17_new_offering_and_bundle_price_without_code_changes(self):
		pottery = self._offering("Pottery", [(18, "09:00", "12:00")], price=150)
		weaving = self._offering("Weaving", [(18, "13:00", "16:00")], price=150)
		frappe.get_doc({
			"doctype": "Workshop Bundle Discount", "title": f"Pick both {self.tag}", "status": "Active",
			"offerings": [{"workshop_offering": pottery}, {"workshop_offering": weaving}],
			"discount_type": "Fixed Amount", "discount_value": 50, "invoice_description": "Both workshops – $50 off",
		}).insert(ignore_permissions=True)
		email, _parent, _student = self._family()
		invoice = self._invoice(self._submit(email, [pottery, weaving]))
		self.assertEqual(flt(invoice.grand_total), 250)

	def test_18_same_day_anime_and_oil_painting_overlap(self):
		email, _parent, _student = self._family()
		self._assert_review(self._submit(email, [self.days[0], self.oil]), "overlap on Mon 11 Jan 2027")

	def test_19_admin_registration_costs_the_same_as_website(self):
		from qas_custom.services.workshops import (
			activate_school_admin_workshop_enrollment_data,
			create_school_admin_workshop_enrollment_data,
			create_school_admin_workshop_invoice_data,
		)

		website_email, _parent, _student = self._family()
		website = self._invoice(self._submit(website_email, self.days))
		_email, parent, student = self._family(child="Mia Wong", dob="2016-04-04")
		names = []
		for offering in self.days:
			created = create_school_admin_workshop_enrollment_data({
				"workshop_offering": offering, "student": student, "parent": parent, "enrollment_date": "2026-12-15",
			})
			names.append(created["enrollment"]["name"])
			activate_school_admin_workshop_enrollment_data(names[-1])
		result = create_school_admin_workshop_invoice_data(names[2])
		admin = frappe.get_doc("Sales Invoice", result["invoice"])

		self.assertEqual(sorted(result["workshop_enrollments"]), sorted(names))
		self.assertEqual(flt(admin.grand_total), flt(website.grand_total))
		self.assertEqual(self._adjustments(admin), self._adjustments(website))

	def test_20_bundle_change_applies_to_new_drafts_only(self):
		first_email, _parent, _student = self._family()
		first = self._invoice(self._submit(first_email, self.days))
		self.bundle.reload()
		self.bundle.discount_value = 30
		self.bundle.save(ignore_permissions=True)
		second_email, _parent, _student = self._family(child="Mia Wong", dob="2016-04-04")
		second = self._invoice(self._submit(second_email, self.days, student="Mia Wong", age=None, dob="2016-04-04"))

		self.assertEqual(flt(second.grand_total), 700)
		first.reload()
		self.assertEqual(flt(first.grand_total), 800)

	# Section 5.6 and draft behaviour

	def test_second_child_submission_reuses_family_workshop_draft(self):
		email, parent, _student = self._family()
		self._child(parent, "Max Chen", "2014-08-08")
		first = self._submit(email, self.days[:1])
		second = self._submit(email, self.days[:1], student="Max Chen", age=12)
		self.assertEqual(first["invoice"], second["invoice"])
		invoice = self._invoice(second)
		self.assertEqual(flt(invoice.grand_total), 340)
		self.assertEqual(len(invoice.items), 2)

	def test_engine_discounts_stay_editable_in_draft_editor(self):
		from qas_custom.services.school_admin import update_school_admin_draft_invoice_data

		email, _parent, _student = self._family()
		invoice = self._invoice(self._submit(email, self.days))
		adjustments = [{"description": row.description, "amount": row.tax_amount} for row in invoice.taxes if row.get("qas_is_invoice_adjustment")]
		adjustments.append({"description": "Extra 5% courtesy", "amount": -50})
		update_school_admin_draft_invoice_data(invoice.name, {"adjustments": adjustments})
		invoice.reload()
		self.assertEqual(self._adjustments(invoice), [-200, -50])
		self.assertEqual(flt(invoice.grand_total), 750)

	def _submit_as_guest(self, *args, **kwargs):
		"""The website calls the webhook without a session, exactly like production."""
		frappe.set_user("Guest")
		try:
			return self._submit(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def test_guest_call_enrolls_one_early_bird_day(self):
		email, _parent, _student = self._family()
		result = self._submit_as_guest(email, self.days[:1])
		invoice = self._invoice(result)
		self.assertEqual(flt(invoice.grand_total), 170)
		self.assertEqual(self._adjustments(invoice), [-30])
		inquiry = frappe.get_doc("Inquiry", result["inquiry"])
		self.assertEqual(inquiry.status, "Converted")
		self.assertFalse(inquiry.current_appointment_time)
		self.assertEqual(inquiry.campus, self.campus)
		self.assertEqual(frappe.session.user, "Administrator")

	def test_guest_call_five_days_get_bundle(self):
		email, _parent, _student = self._family()
		invoice = self._invoice(self._submit_as_guest(email, self.days))
		self.assertEqual(flt(invoice.grand_total), 800)
		self.assertEqual(self._adjustments(invoice), [-200])

	def test_guest_call_from_new_family_needs_review(self):
		email = f"guest-new-{self.tag}@example.com"
		result = self._submit_as_guest(email, self.days[:1])
		self._assert_review(result, "No existing family")
		self.assertFalse(frappe.db.exists("User", email))

	def test_guest_call_records_needs_review(self):
		email, _parent, _student = self._family()
		result = self._submit_as_guest(email, self.days[:1] + ["WSO-DOES-NOT-EXIST"])
		self._assert_review(result, "WSO-DOES-NOT-EXIST")
		inquiry = frappe.get_doc("Inquiry", result["inquiry"])
		self.assertFalse(inquiry.current_appointment_time)
		self.assertEqual(inquiry.campus, self.campus)

	def test_guest_call_with_wrong_secret_creates_nothing(self):
		email = f"guest-secret-{self.tag}@example.com"
		before = frappe.db.count("Inquiry")
		with self.assertRaises(frappe.PermissionError):
			self._submit_as_guest(email, self.days[:1], secret="wrong")
		self.assertEqual(frappe.db.count("Inquiry"), before)

	def test_guest_repeat_call_returns_first_result(self):
		email, parent, _student = self._family()
		key = f"qas-website:workshop:guest:{self.tag}"
		first = self._submit_as_guest(email, self.days[:1], key=key)
		second = self._submit_as_guest(email, self.days[:1], key=key)
		self.assertTrue(second["duplicate"])
		self.assertEqual(first["invoice"], second["invoice"])
		self.assertEqual(frappe.db.count("Workshop Enrollment", {"parent": parent}), 1)

	def test_parent_note_is_kept_on_the_inquiry(self):
		email, _parent, _student = self._family()
		result = self._submit(email, self.days[:1], notes="Lily is allergic to peanuts.")
		notes = frappe.get_all("Inquiry Note", filters={"inquiry": result["inquiry"]}, pluck="note")
		self.assertTrue(any("allergic to peanuts" in note for note in notes))

	def test_website_workshop_invoice_filter(self):
		from qas_custom.services.school_admin import _get_invoice_rows

		email, _parent, _student = self._family()
		invoice = self._invoice(self._submit(email, self.days[:1]))
		rows = _get_invoice_rows(status="Draft", source="Website Workshop", limit=200)
		self.assertIn(invoice.name, [row.get("name") for row in rows])
