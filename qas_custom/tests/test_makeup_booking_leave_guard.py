from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from qas_custom.modules.makeup import commands, eligibility


def _fake_frappe():
	return SimpleNamespace(throw=Mock(side_effect=ValueError("makeup booking")))


def _commands_frappe(attendance_row):
	return SimpleNamespace(
		get_doc=Mock(return_value=frappe._dict(name="CS", weekly_timeslot="W")),
		get_cached_doc=Mock(return_value=frappe._dict(course="Art")),
		db=SimpleNamespace(get_value=Mock(return_value=attendance_row)),
		throw=Mock(side_effect=AssertionError("unexpected throw")),
		PermissionError=frappe.PermissionError,
	)


class TestMakeupBookingLeaveGuard(TestCase):
	def test_makeup_booking_rows_are_detected(self):
		for row in (
			{"source_doctype": "Makeup Voucher", "enrollment_type": "Makeup"},
			{"source_doctype": "Enrollment", "makeup_voucher": "MV-1"},
			{"enrollment_type": "Makeup"},
		):
			self.assertTrue(eligibility.is_makeup_booking_row(row), row)
		for row in (
			{"source_doctype": "Enrollment", "enrollment_type": "Full-Term"},
			{"source_doctype": "Enrollment", "enrollment_type": "Trial"},
			{"enrollment_type": "Pay-as-you-go"},
		):
			self.assertFalse(eligibility.is_makeup_booking_row(row), row)

	def test_leave_session_lookup_rejects_makeup_booking(self):
		row = frappe._dict(name="CAE-1", status="To be started", enrollment_type="Makeup",
			source_doctype="Makeup Voucher", makeup_voucher="MV-1")
		with patch.object(commands, "frappe", _commands_frappe(row)), \
			patch.object(eligibility, "frappe", _fake_frappe()):
			with self.assertRaisesRegex(ValueError, "makeup booking"):
				commands._get_leave_session(student="S", course_session="CS")

	def test_leave_session_lookup_allows_regular_enrollment(self):
		row = frappe._dict(name="CAE-1", status="To be started", enrollment_type="Full-Term",
			source_doctype="Enrollment", makeup_voucher=None)
		fake = _fake_frappe()
		with patch.object(commands, "frappe", _commands_frappe(row)), \
			patch.object(eligibility, "frappe", fake):
			commands._get_leave_session(student="S", course_session="CS", allow_started_session=True)
		fake.throw.assert_not_called()

	def test_leave_request_hook_does_not_mark_makeup_booking_as_leave(self):
		row = frappe._dict(name="CAE-1", status="To be started", course_session="CS",
			source_doctype="Makeup Voucher", enrollment_type="Makeup", makeup_voucher="MV-1")
		doc = frappe._dict(name="LR-1", course_session="CS", student="S")
		fake_commands = SimpleNamespace(db=SimpleNamespace(get_value=Mock(return_value="CAE-1")), get_doc=Mock(return_value=row),
			session=SimpleNamespace(user="admin"), throw=Mock(side_effect=AssertionError("unexpected throw")))
		with patch.object(commands, "frappe", fake_commands), \
			patch.object(commands, "update_attendance_status") as update_status, \
			patch.object(eligibility, "frappe", _fake_frappe()):
			with self.assertRaisesRegex(ValueError, "makeup booking"):
				commands._mark_leave_attendance(doc)
		update_status.assert_not_called()

	def test_cancel_makeup_returns_original_voucher(self):
		attendance = Mock(status="To be started")
		voucher = Mock(name="MV-1")
		values = {"status": "Used", "used_on_session": "CS-MAKEUP", "student": "S", "course": "Realistic Art - Advanced"}
		voucher.get.side_effect = values.get
		voucher.name = "MV-1"
		with patch.object(commands, "_get_voucher_used_by_student", return_value="S"), \
			patch.object(commands, "_get_makeup_booking_attendance", return_value=attendance), \
			patch.object(commands, "_build_redeem_session_payload", return_value={}), \
			patch.object(commands, "_set_voucher_used_by_student"), \
			patch.object(commands, "_build_makeup_voucher_payload", return_value={}):
			commands.cancel_makeup_booking_core(voucher, confirm_cancel=1)
		self.assertEqual(attendance.status, "Cancelled")
		self.assertEqual(voucher.status, "Valid")
		self.assertIsNone(voucher.used_on_session)
		voucher.save.assert_called_once()
