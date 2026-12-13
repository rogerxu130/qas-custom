from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qas_custom.modules.makeup.commands import _get_leave_session, _queue_leave_requested_notification
from qas_custom.services.school_admin import _build_school_admin_leave_session_options


class TestSchoolAdminRetroactiveLeave(TestCase):
	def test_options_only_include_eligible_active_term_rows(self):
		attendance_rows = [
			self._attendance("ATT-PAST", "CS-PAST", "Absent"),
			self._attendance("ATT-FUTURE", "CS-FUTURE", "To be started"),
			self._attendance("ATT-PRESENT", "CS-PRESENT", "Present"),
		]
		sessions = [
			self._session("CS-PAST", "2026-07-08"),
			self._session("CS-FUTURE", "2026-07-22"),
			self._session("CS-PRESENT", "2026-07-09"),
		]
		rows = _build_school_admin_leave_session_options(
			attendance_rows=attendance_rows,
			enrollment_rows=[{
				"name": "ENR-001", "student": "STU-001", "term": "TERM-ACTIVE",
				"weekly_timeslot": "WT-001", "enrollment_type": "Full-Term", "status": "Active",
			}],
			term_rows=[{
				"name": "TERM-ACTIVE", "term_name": "Term 3 2026", "start_date": "2026-07-01",
				"end_date": "2026-09-30", "status": "Active",
			}],
			session_rows=sessions,
			timeslot_map={"WT-001": self._timeslot()},
			current_datetime=datetime(2026, 7, 15, 12, 0),
		)

		self.assertEqual([row["session_id"] for row in rows], ["CS-PAST", "CS-FUTURE"])
		self.assertTrue(rows[0]["is_past"])
		self.assertFalse(rows[1]["is_past"])

	def _options(self, term_status, enrollment_status="Active", attendance_status="Absent"):
		return _build_school_admin_leave_session_options(
			attendance_rows=[
				self._attendance("ATT-1", "CS-1", attendance_status),
				self._attendance("ATT-2", "CS-2", attendance_status),
			],
			enrollment_rows=[{
				"name": "ENR-001", "student": "STU-001", "term": "TERM-OLD",
				"weekly_timeslot": "WT-001", "enrollment_type": "Full-Term", "status": enrollment_status,
			}],
			term_rows=[{
				"name": "TERM-OLD", "term_name": "Term 2 2026", "start_date": "2026-04-01",
				"end_date": "2026-06-30", "status": term_status,
			}],
			session_rows=[self._session("CS-1", "2026-06-10"), self._session("CS-2", "2026-06-17")],
			timeslot_map={"WT-001": self._timeslot()},
			current_datetime=datetime(2026, 7, 15, 12, 0),
		)

	def test_previous_terms_are_included_latest_class_first(self):
		for term_status in ("Completed", "Archived"):
			for enrollment_status in ("Active", "Completed"):
				with self.subTest(term=term_status, enrollment=enrollment_status):
					rows = self._options(term_status, enrollment_status)
					self.assertEqual([row["session_id"] for row in rows], ["CS-2", "CS-1"])
					self.assertTrue(all(row["term_closed"] and row["is_past"] for row in rows))
					self.assertEqual(rows[0]["term_label"], "Term 2 2026")

	def test_ineligible_terms_enrollments_and_attendance_stay_excluded(self):
		for kwargs in (
			{"term_status": "Upcoming"},
			{"term_status": "Active", "enrollment_status": "Completed"},
			{"term_status": "Archived", "enrollment_status": "Cancelled"},
			{"term_status": "Archived", "enrollment_status": "Inactive"},
			{"term_status": "Archived", "attendance_status": "Present"},
			{"term_status": "Archived", "attendance_status": "Leave"},
		):
			with self.subTest(**kwargs):
				self.assertEqual(self._options(**kwargs), [])

	def test_current_term_is_listed_before_previous_terms(self):
		old = {**self._attendance("ATT-OLD", "CS-OLD", "Absent"), "source_document": "ENR-OLD"}
		enrollment = {"student": "STU-001", "weekly_timeslot": "WT-001", "enrollment_type": "Full-Term", "status": "Active"}
		rows = _build_school_admin_leave_session_options(
			attendance_rows=[old, self._attendance("ATT-NEW", "CS-NEW", "Absent")],
			enrollment_rows=[
				{**enrollment, "name": "ENR-OLD", "term": "TERM-OLD"},
				{**enrollment, "name": "ENR-001", "term": "TERM-NEW"},
			],
			term_rows=[
				{"name": "TERM-OLD", "start_date": "2026-04-01", "end_date": "2026-06-30", "status": "Archived"},
				{"name": "TERM-NEW", "start_date": "2026-07-01", "end_date": "2026-09-30", "status": "Active"},
			],
			session_rows=[self._session("CS-OLD", "2026-06-17"), self._session("CS-NEW", "2026-07-08")],
			timeslot_map={"WT-001": self._timeslot()},
			current_datetime=datetime(2026, 7, 15, 12, 0),
		)
		self.assertEqual([row["session_id"] for row in rows], ["CS-NEW", "CS-OLD"])

	def test_admin_policy_accepts_exact_absent_past_attendance(self):
		fake_frappe = self._fake_frappe("Absent")
		with patch("qas_custom.modules.makeup.commands.frappe", fake_frappe), patch(
			"qas_custom.modules.makeup.commands.now_datetime", return_value=datetime(2026, 7, 15, 12, 0),
		):
			_session, attendance, _timeslot = _get_leave_session(
				"STU-001", "CS-PAST", allowed_attendance_statuses=("To be started", "Absent"),
				allow_started_session=True, attendance_entry="ATT-001",
			)
		self.assertEqual(attendance.status, "Absent")
		self.assertEqual(fake_frappe.db.get_value.call_args.args[1]["name"], "ATT-001")

	def test_parent_default_rejects_absent_session(self):
		fake_frappe = self._fake_frappe("Absent", rejected=True)
		with patch("qas_custom.modules.makeup.commands.frappe", fake_frappe):
			with self.assertRaisesRegex(RuntimeError, "not eligible"):
				_get_leave_session("STU-001", "CS-PAST")

	@patch("qas_custom.modules.makeup.commands.enqueue_session_staff_notification")
	def test_retroactive_leave_skips_staff_notification(self, mock_enqueue):
		result = _queue_leave_requested_notification(
			notify_staff=False, course_session="CS-PAST", student="STU-001", leave_request="LR-001",
		)
		self.assertEqual(result, {"skipped": True, "reason": "retroactive_school_admin_leave"})
		mock_enqueue.assert_not_called()

	@staticmethod
	def _attendance(name, session, status):
		return {
			"name": name, "student": "STU-001", "course_session": session, "status": status,
			"enrollment_type": "Full-Term", "source_doctype": "Enrollment", "source_document": "ENR-001",
		}

	@staticmethod
	def _session(name, date):
		return {"name": name, "session_date": date, "weekly_timeslot": "WT-001", "status": "Scheduled"}

	@staticmethod
	def _timeslot():
		return {
			"course": "Creative Art", "campus": "Upper Mount Gravatt", "classroom": "Room 3",
			"teacher": "Teacher One", "day_of_week": "Wednesday", "start_time": "16:00:00",
			"end_time": "17:30:00",
		}

	@staticmethod
	def _fake_frappe(status, rejected=False):
		return SimpleNamespace(
			get_doc=Mock(return_value=SimpleNamespace(
				name="CS-PAST", weekly_timeslot="WT-001", session_date="2026-07-08",
			)),
			db=SimpleNamespace(get_value=Mock(return_value=SimpleNamespace(name="ATT-001", status=status))),
			get_cached_doc=Mock(return_value=SimpleNamespace(course="Creative Art", start_time="16:00:00")),
			throw=Mock(side_effect=RuntimeError("not eligible") if rejected else None),
		)
