from datetime import date, time, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from qas_custom.services import workshop_website_registration as registration
from qas_custom.services.workshop_website_registration import (
	ReviewRequired,
	_offering_ids,
	age_on,
	brisbane_date,
	match_family,
	match_student,
	overlap_reasons,
	plan_registration,
	submitted_age_note,
	submitted_student_age,
)


MODULE = "qas_custom.services.workshop_website_registration"


def offering(name, title, *, status="Open", minimum=5, maximum=18, capacity=0, campus="UMG"):
	return frappe._dict(name=name, title=title, status=status, campus=campus, capacity=capacity,
		minimum_age=minimum, maximum_age=maximum)


def session(offering_name, day, start="09:30:00", end="16:00:00"):
	return frappe._dict(workshop_offering=offering_name, session_date=date(2027, 1, day),
		start_time=timedelta(hours=int(start[:2]), minutes=int(start[3:5])),
		end_time=timedelta(hours=int(end[:2]), minutes=int(end[3:5])))


OFFERINGS = {
	"WSO-9": offering("WSO-9", "Anime Ita Bag & Badges"),
	"WSO-10": offering("WSO-10", "Clay Charms & Pet Keychains"),
	"WSO-14": offering("WSO-14", "5-Day Oil Painting Program", minimum=9, capacity=40),
}
SESSIONS = {
	"WSO-9": [session("WSO-9", 11)],
	"WSO-10": [session("WSO-10", 12)],
	"WSO-14": [session("WSO-14", day) for day in range(11, 16)],
}


class FakeFrappe:
	"""Just enough of frappe for planning: data lives in plain dictionaries."""

	def __init__(self, *, offerings=OFFERINGS, sessions=SESSIONS, users=(), parents=None, customers=(),
			students=(), enrollments=(), counts=None):
		self.offerings = offerings
		self.sessions = sessions
		self.users = list(users)
		self.parents = parents or {}
		self.customers = list(customers)
		self.students = list(students)
		self.enrollments = list(enrollments)
		self.counts = counts or {}
		self.db = SimpleNamespace(has_column=lambda *_: True, count=self._count)
		self._dict = frappe._dict

	def get_all(self, doctype, filters=None, fields=None, pluck=None, **_kwargs):
		filters = filters or {}
		if doctype == "Workshop Offering":
			return [row for name, row in self.offerings.items() if name in filters["name"][1]]
		if doctype == "Workshop Session":
			return [row for name in filters["workshop_offering"][1] for row in self.sessions.get(name, [])]
		if doctype == "User":
			return [user for user in self.users if user == (filters.get("name") or filters.get("email"))]
		if doctype == "Parent":
			if "linked_user" in filters:
				return [name for name, values in self.parents.items() if values.get("linked_user") in filters["linked_user"][1]]
			return [name for name, values in self.parents.items() if values.get("customer") in filters["customer"][1]]
		if doctype == "Customer":
			return list(self.customers)
		if doctype == "Student":
			return [row for row in self.students if row.guardian == filters["guardian"]]
		if doctype == "Workshop Enrollment":
			return [row["workshop_offering"] for row in self.enrollments
				if row["student"] == filters["student"] and row["workshop_offering"] in filters["workshop_offering"][1]]
		raise AssertionError(doctype)

	def _count(self, doctype, filters):
		return self.counts.get(filters["workshop_offering"], 0)


def payload(**values):
	base = {
		"student_name": "Lily Chen",
		"student_age": "9",
		"submitted_at": "2026-12-15T10:00:00+10:00",
		"offerings": ["WSO-9", "WSO-10"],
	}
	base.update(values)
	return base


class TestHelpers(TestCase):
	def test_brisbane_date_converts_utc_to_brisbane_business_day(self):
		self.assertEqual(brisbane_date("2026-12-31T15:30:00Z"), date(2027, 1, 1))
		self.assertEqual(brisbane_date("2027-01-01T23:59:00+10:00"), date(2027, 1, 1))
		self.assertEqual(brisbane_date("2027-01-01T14:00:00Z"), date(2027, 1, 2))
		self.assertEqual(brisbane_date("2027-01-01T09:00:00"), date(2027, 1, 1))
		self.assertIsNone(brisbane_date("not a date"))
		self.assertIsNone(brisbane_date(None))

	def test_age_counts_completed_years_on_session_date(self):
		self.assertEqual(age_on(date(2017, 3, 2), date(2027, 1, 11)), 9)
		self.assertEqual(age_on(date(2018, 1, 12), date(2027, 1, 11)), 8)
		self.assertEqual(age_on(date(2018, 1, 11), date(2027, 1, 11)), 9)

	def test_offering_ids_accept_lists_json_and_text_without_duplicates(self):
		self.assertEqual(_offering_ids(["WSO-9", " WSO-10 ", "WSO-9", ""]), ["WSO-9", "WSO-10"])
		self.assertEqual(_offering_ids('["WSO-9","WSO-10"]'), ["WSO-9", "WSO-10"])
		self.assertEqual(_offering_ids("WSO-9, WSO-10"), ["WSO-9", "WSO-10"])
		self.assertEqual(_offering_ids(None), [])

	def test_overlap_is_found_from_session_dates_and_times(self):
		reasons = overlap_reasons(["WSO-9", "WSO-14"], OFFERINGS, SESSIONS)
		self.assertEqual(reasons, ["Anime Ita Bag & Badges and 5-Day Oil Painting Program overlap on Mon 11 Jan 2027."])

	def test_same_day_without_time_overlap_is_allowed(self):
		sessions = {"A": [session("A", 11, "09:00:00", "12:00:00")], "B": [session("B", 11, "12:00:00", "15:00:00")]}
		offerings = {"A": offering("A", "Morning"), "B": offering("B", "Afternoon")}
		self.assertEqual(overlap_reasons(["A", "B"], offerings, sessions), [])


class TestMatching(TestCase):
	def test_family_matches_by_user_and_customer_email(self):
		fake = FakeFrappe(users=["amy@example.com"], parents={"PAR-1": {"linked_user": "amy@example.com", "customer": "CUS-1"}},
			customers=["CUS-1"])
		with patch(MODULE + ".frappe", fake):
			self.assertEqual(match_family("amy@example.com"), "PAR-1")

	def test_new_email_has_no_family(self):
		with patch(MODULE + ".frappe", FakeFrappe()):
			self.assertIsNone(match_family("new@example.com"))

	def test_email_matching_two_families_needs_review(self):
		fake = FakeFrappe(users=["amy@example.com"], parents={
			"PAR-1": {"linked_user": "amy@example.com", "customer": "CUS-1"},
			"PAR-2": {"linked_user": "other@example.com", "customer": "CUS-2"},
		}, customers=["CUS-2"])
		with patch(MODULE + ".frappe", fake):
			with self.assertRaisesRegex(ReviewRequired, "Email matches 2 families: PAR-1, PAR-2"):
				match_family("amy@example.com")

	def _students(self, *rows):
		return FakeFrappe(students=[frappe._dict(guardian="PAR-1", **row) for row in rows])

	def test_student_matches_normalised_name_whatever_the_birth_date(self):
		fake = self._students(
			{"name": "STU-1", "student_name": "  lily   CHEN", "date_of_birth": "2017-03-02"},
			{"name": "STU-2", "student_name": "Max Chen", "date_of_birth": "2015-01-01"},
		)
		with patch(MODULE + ".frappe", fake):
			self.assertEqual(match_student("PAR-1", "Lily Chen")["name"], "STU-1")

	def test_student_without_birth_date_still_matches(self):
		with patch(MODULE + ".frappe", self._students({"name": "STU-1", "student_name": "Lily Chen", "date_of_birth": None})):
			self.assertEqual(match_student("PAR-1", "Lily Chen")["name"], "STU-1")

	def test_new_child_in_existing_family_needs_review(self):
		with patch(MODULE + ".frappe", self._students({"name": "STU-1", "student_name": "Max Chen", "date_of_birth": "2015-01-01"})):
			with self.assertRaises(ReviewRequired) as caught:
				match_student("PAR-1", "Lily Chen")
		self.assertEqual(str(caught.exception),
			'No existing student named "Lily Chen" in family PAR-1. New student — please create manually.')

	def test_two_children_with_the_same_name_need_review(self):
		fake = self._students(
			{"name": "STU-1", "student_name": "Lily Chen", "date_of_birth": "2017-03-02"},
			{"name": "STU-2", "student_name": "lily chen", "date_of_birth": None},
		)
		with patch(MODULE + ".frappe", fake):
			with self.assertRaises(ReviewRequired) as caught:
				match_student("PAR-1", "Lily Chen")
		self.assertEqual(str(caught.exception), 'More than one student named "Lily Chen" in family PAR-1.')


class TestSubmittedAge(TestCase):
	TODAY = date(2026, 12, 15)

	def test_student_age_accepts_numbers_and_digit_text(self):
		for value in (8, "8", " 8 ", 8.0, 1, "25"):
			self.assertEqual(submitted_student_age({"student_age": value}, self.TODAY)[0], int(float(str(value).strip())))

	def test_student_age_wins_over_date_of_birth(self):
		self.assertEqual(submitted_student_age({"student_age": "8", "date_of_birth": "2010-01-01"}, self.TODAY), (8, None))

	def test_old_forms_send_date_of_birth(self):
		self.assertEqual(submitted_student_age({"date_of_birth": "2017-03-02"}, self.TODAY), (None, date(2017, 3, 2)))

	def test_missing_or_invalid_age_needs_review(self):
		for values in ({}, {"student_age": ""}, {"student_age": "abc"}, {"student_age": "8.5"}, {"student_age": "-3"},
				{"student_age": True}, {"student_age": "eight"}, {"date_of_birth": "not a date"},
				{"date_of_birth": "2026-12-15"}, {"student_age": "x", "date_of_birth": "2017-03-02"}):
			with self.subTest(values=values):
				with self.assertRaises(ReviewRequired) as caught:
					submitted_student_age(values, self.TODAY)
				self.assertEqual(str(caught.exception), "Student age is missing or invalid.")

	def test_age_outside_1_to_25_needs_review(self):
		for value in ("0", 26, "99"):
			with self.subTest(value=value):
				with self.assertRaisesRegex(ReviewRequired, r"Student age \d+ is outside the accepted range 1–25\."):
					submitted_student_age({"student_age": value}, self.TODAY)

	def test_age_is_noted_on_the_inquiry(self):
		self.assertEqual(submitted_age_note({"student_age": 8}), "Parent entered student age 8.")
		self.assertEqual(submitted_age_note({"date_of_birth": "2017-03-02"}), "Parent entered date of birth 2017-03-02.")
		self.assertEqual(submitted_age_note({"student_age": "8", "date_of_birth": "2017-03-02"}),
			"Parent entered student age 8 and date of birth 2017-03-02.")
		self.assertIsNone(submitted_age_note({}))


class TestPlanning(TestCase):
	NO_DOB = frappe._dict(name="STU-1", date_of_birth=None)

	def _plan(self, fake=None, **values):
		fake = fake or FakeFrappe()
		with patch(MODULE + ".frappe", fake), \
			patch(MODULE + ".match_family", return_value=values.pop("family", "PAR-1")), \
			patch(MODULE + ".match_student", return_value=values.pop("student", self.NO_DOB)):
			return plan_registration(payload(**values), email="amy@example.com")

	def test_valid_submission_plans_enrollments_and_brisbane_pricing_date(self):
		plan = self._plan(submitted_at="2026-12-31T15:30:00Z")
		self.assertEqual(plan["offerings"], ["WSO-9", "WSO-10"])
		self.assertEqual(plan["pricing_date"], date(2027, 1, 1))
		self.assertEqual((plan["family"], plan["student"]), ("PAR-1", "STU-1"))
		self.assertEqual((plan["student_age"], plan["date_of_birth"]), (9, None))
		self.assertEqual(plan["campus"], "UMG")

	def test_old_payload_with_date_of_birth_still_plans(self):
		plan = self._plan(student_age=None, date_of_birth="2017-03-02", offerings=["WSO-14"])
		self.assertEqual(plan["offerings"], ["WSO-14"])
		self.assertEqual((plan["student_age"], plan["date_of_birth"]), (None, date(2017, 3, 2)))

	def test_new_family_needs_review(self):
		with self.assertRaises(ReviewRequired) as caught:
			self._plan(family=None)
		self.assertEqual(str(caught.exception), "No existing family for amy@example.com. New family — please create manually.")

	def test_system_birth_date_decides_age(self):
		too_young = frappe._dict(name="STU-1", date_of_birth="2019-06-01")
		with self.assertRaisesRegex(ReviewRequired, r"^Age 7 is below minimum 9 for 5-Day Oil Painting Program \(Mon 11 – Fri 15 Jan 2027\)\.$"):
			self._plan(student=too_young, student_age="12", offerings=["WSO-14"])
		old_enough = frappe._dict(name="STU-1", date_of_birth="2016-01-01")
		self.assertEqual(self._plan(student=old_enough, student_age="6", offerings=["WSO-14"])["offerings"], ["WSO-14"])

	def test_typed_age_decides_when_system_has_no_birth_date(self):
		with self.assertRaisesRegex(ReviewRequired, r"^Age 7 is below minimum 9 for 5-Day Oil Painting Program"):
			self._plan(student_age="7", offerings=["WSO-14"])
		with self.assertRaisesRegex(ReviewRequired, r"^Age 7 is below minimum 9"):
			self._plan(student_age=None, date_of_birth="2019-06-01", offerings=["WSO-14"])
		with self.assertRaisesRegex(ReviewRequired, r"^Age 19 is above maximum 18 for Anime Ita Bag"):
			self._plan(student_age=19, offerings=["WSO-9"])

	def test_student_age_wins_over_date_of_birth_in_the_payload(self):
		with self.assertRaisesRegex(ReviewRequired, r"^Age 6 is below minimum 9"):
			self._plan(student_age="6", date_of_birth="2010-01-01", offerings=["WSO-14"])

	def test_unknown_and_closed_offerings_are_named(self):
		offerings = dict(OFFERINGS, **{"WSO-10": offering("WSO-10", "Clay Charms & Pet Keychains", status="Closed")})
		with self.assertRaises(ReviewRequired) as caught:
			self._plan(FakeFrappe(offerings=offerings), offerings=["WSO-404", "WSO-10"])
		message = str(caught.exception)
		self.assertIn('Workshop Offering "WSO-404" was not found.', message)
		self.assertIn("Clay Charms & Pet Keychains (Tue 12 Jan 2027) is Closed, not Open.", message)

	def test_anime_day_and_oil_painting_overlap(self):
		with self.assertRaisesRegex(ReviewRequired, "overlap on Mon 11 Jan 2027"):
			self._plan(offerings=["WSO-9", "WSO-14"])

	def test_full_offering_needs_review(self):
		with self.assertRaisesRegex(ReviewRequired, r"is full \(capacity 40\)"):
			self._plan(FakeFrappe(counts={"WSO-14": 40}), offerings=["WSO-14"])

	def test_partial_duplicate_skips_the_booked_offering(self):
		fake = FakeFrappe(enrollments=[{"student": "STU-1", "workshop_offering": "WSO-9"}])
		plan = self._plan(fake)
		self.assertEqual(plan["offerings"], ["WSO-10"])
		self.assertEqual(plan["skipped_duplicates"], ["WSO-9"])

	def test_all_duplicates_need_review(self):
		fake = FakeFrappe(enrollments=[{"student": "STU-1", "workshop_offering": name} for name in ("WSO-9", "WSO-10")])
		with self.assertRaisesRegex(ReviewRequired, "already registered for every selected Workshop"):
			self._plan(fake)

	def test_missing_offerings_or_age_need_review(self):
		with self.assertRaisesRegex(ReviewRequired, "No Workshop was selected"):
			self._plan(offerings=[])
		with self.assertRaisesRegex(ReviewRequired, "Student age is missing or invalid"):
			self._plan(student_age="")
		with self.assertRaisesRegex(ReviewRequired, r"Student age 30 is outside the accepted range 1–25"):
			self._plan(student_age="30")
		with self.assertRaisesRegex(ReviewRequired, "submitted_at is missing"):
			self._plan(submitted_at="")


class TestOrchestration(TestCase):
	def _doc(self):
		doc = frappe._dict(name="INQ-1", status="Needs Review", review_reason=None, converted_invoice=None,
			workshop_registration_result=None, raw_webhook_payload="{}")
		doc.insert = Mock()
		doc.reload = Mock()
		doc.save = Mock()
		return doc

	def _run(self, *, plan=None, complete=None, existing=None, token=None):
		doc = self._doc()
		db = SimpleNamespace(savepoint=Mock(), rollback=Mock(), set_value=Mock())
		fake = SimpleNamespace(db=db, throw=frappe.throw, ValidationError=frappe.ValidationError,
			DuplicateEntryError=frappe.DuplicateEntryError, UniqueValidationError=frappe.UniqueValidationError)
		with patch(MODULE + ".frappe", fake), \
			patch(MODULE + ".inquiries._get_payload", side_effect=lambda value: value), \
			patch(MODULE + ".inquiries._validate_webhook_token", side_effect=token), \
			patch(MODULE + ".validate_email_address"), \
			patch(MODULE + "._existing_submission", return_value=existing), \
			patch(MODULE + "._new_inquiry", return_value=doc), \
			patch(MODULE + ".plan_registration", side_effect=plan, return_value={"offerings": []}), \
			patch(MODULE + "._complete", side_effect=complete) as completed, \
			patch(MODULE + ".add_system_note", create=True), \
			patch("qas_custom.modules.notifications.inquiry_admin_notifications.queue_inquiry_admin_notification") as notify:
			result = registration.create_registration({
				"external_submission_id": "qas-website:workshop:1:1", "email": "Amy@Example.com ", "parent_name": "Amy",
			})
		return SimpleNamespace(result=result, doc=doc, db=db, completed=completed, notify=notify)

	def test_review_rolls_back_to_savepoint_and_records_reason(self):
		run = self._run(plan=ReviewRequired("Email matches 2 families: PAR-1, PAR-2."))
		run.db.rollback.assert_called_once_with(save_point="workshop_registration")
		run.completed.assert_not_called()
		self.assertEqual(run.result, {"status": "needs_review", "duplicate": False, "inquiry": "INQ-1",
			"review_reason": "Email matches 2 families: PAR-1, PAR-2."})
		run.notify.assert_called_once_with(run.doc)

	def test_failure_while_writing_rolls_back_everything_but_the_inquiry(self):
		run = self._run(complete=frappe.ValidationError("Workshop invoice item is not configured."))
		run.db.rollback.assert_called_once_with(save_point="workshop_registration")
		self.assertEqual(run.result["status"], "needs_review")
		self.assertEqual(run.result["review_reason"], "Automatic registration failed: Workshop invoice item is not configured.")

	def test_repeated_submission_returns_first_result(self):
		first = {"status": "enrolled", "duplicate": True, "inquiry": "INQ-1"}
		run = self._run(existing=first)
		self.assertIs(run.result, first)
		run.completed.assert_not_called()
		run.notify.assert_not_called()

	def test_wrong_secret_stops_before_any_record(self):
		with self.assertRaises(frappe.PermissionError):
			self._run(token=frappe.PermissionError("Invalid inquiry webhook token."))

	def test_enrolled_response_shape(self):
		doc = frappe._dict(name="INQ-1", status="Converted", converted_invoice="ACC-SINV-1",
			workshop_registration_result='{"workshop_enrollments": ["WEN-1"], "invoice_total": 340}')
		self.assertEqual(registration.response(doc), {
			"status": "enrolled", "duplicate": False, "inquiry": "INQ-1",
			"workshop_enrollments": ["WEN-1"], "invoice": "ACC-SINV-1", "invoice_total": 340.0,
		})


class TestInquiryCampus(TestCase):
	def test_campus_is_set_only_when_every_offering_shares_it(self):
		single = registration._single_campus
		self.assertEqual(single([{"campus": "UMG"}, {"campus": "UMG"}]), "UMG")
		self.assertIsNone(single([{"campus": "UMG"}, {"campus": "Sunnybank"}]))
		self.assertIsNone(single([{"campus": None}]))
		self.assertIsNone(single([]))

	def test_appointment_time_is_cleared_after_insert(self):
		run = TestOrchestration("test_review_rolls_back_to_savepoint_and_records_reason")
		outcome = run._run(plan=registration.ReviewRequired("Needs a person."))
		outcome.db.set_value.assert_any_call(
			"Inquiry", outcome.doc.name, "current_appointment_time", None, update_modified=False
		)
		self.assertIsNone(outcome.doc.current_appointment_time)


class TestNoNewRecords(TestCase):
	def test_complete_refuses_without_an_existing_family_and_student(self):
		for family, student in ((None, None), ("PAR-1", None)):
			with self.subTest(family=family, student=student):
				with patch(MODULE + ".frappe.throw", side_effect=frappe.ValidationError), \
						self.assertRaises(frappe.ValidationError):
					registration._complete(frappe._dict(name="INQ-1"), {"family": family, "student": student, "offerings": ["WSO-9"]}, {})

	def test_student_and_parent_creation_paths_are_gone(self):
		self.assertFalse(hasattr(registration, "_create_student"))
		self.assertFalse(hasattr(registration, "_assert_student_name_available"))
