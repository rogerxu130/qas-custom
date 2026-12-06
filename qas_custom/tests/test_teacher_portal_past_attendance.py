from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import frappe

from qas_custom.services import teacher_portal

BRISBANE = ZoneInfo("Australia/Brisbane")


class TestTeacherPortalPastAttendance(TestCase):
    def setUp(self):
        self.teacher = SimpleNamespace(name="T-1", teacher_name="Ms Lin", user="lin@example.com")

    def _mock_sessions_env(self, *, now_dt, timeslots, sessions, term_statuses, attendance_by_session):
        def get_all(doctype, filters=None, fields=None, **_kwargs):
            if doctype == "Weekly Timeslot":
                if filters and "teacher" in filters:
                    return [row for row in timeslots if row.get("teacher") == filters["teacher"]]
                names = set((filters or {}).get("name", ["in", []])[1])
                return [row for row in timeslots if row["name"] in names]
            if doctype == "Course Sessions":
                start_date, end_date = filters["session_date"][1]
                matched = []
                for row in sessions:
                    row_date = frappe.utils.getdate(row["session_date"])
                    if not (start_date <= row_date <= end_date):
                        continue
                    if "weekly_timeslot" in filters and row["weekly_timeslot"] in set(filters["weekly_timeslot"][1]):
                        matched.append(dict(row))
                    elif filters.get("teacher_override") == row.get("teacher_override"):
                        matched.append(dict(row))
                return matched
            if doctype == "Term":
                names = set((filters or {}).get("name", ["in", []])[1])
                return [{"name": name, "status": status} for name, status in term_statuses.items() if name in names]
            if doctype == "Student":
                return []
            return []

        fake_frappe = SimpleNamespace(
            get_all=Mock(side_effect=get_all),
            db=SimpleNamespace(has_column=Mock(return_value=True), get_value=Mock(return_value=None)),
            _dict=frappe._dict,
            throw=lambda message, *_args: (_ for _ in ()).throw(ValueError(message)),
            PermissionError=PermissionError,
        )
        return [
            patch.object(teacher_portal, "frappe", fake_frappe),
            patch.object(teacher_portal, "_require_teacher", return_value=self.teacher),
            patch.object(teacher_portal, "_brisbane_now", return_value=now_dt),
            patch.object(teacher_portal, "_get_attendance_by_session", side_effect=lambda ids: {
                sid: attendance_by_session.get(sid, []) for sid in ids
            }),
        ]

    def test_past_7_days_view_filters_window_open_terms_cancelled_and_unstarted_today_in_reverse_order(self):
        # Brisbane now: 2026-12-06 11:15 (09:00 class has started, 14:00 class has not)
        now_dt = datetime(2026, 12, 6, 11, 15, tzinfo=BRISBANE)
        timeslots = [
            {"name": "WT-OPEN", "term": "TERM-ACTIVE", "course": "Watercolour", "campus": "Sunnybank",
             "classroom": "R1", "teacher": "T-1", "day_of_week": "Sunday", "start_time": "09:00:00", "end_time": "10:30:00"},
            {"name": "WT-CLOSED", "term": "TERM-ARCHIVED", "course": "Sketching", "campus": "Sunnybank",
             "classroom": "R2", "teacher": "T-1", "day_of_week": "Saturday", "start_time": "10:00:00", "end_time": "11:30:00"},
        ]
        sessions = [
            # 8 days ago -> outside 7-day window
            {"name": "CS-8D-AGO", "weekly_timeslot": "WT-OPEN", "session_date": "2026-11-28", "status": "Scheduled",
             "teacher_override": None, "start_time": "09:00:00", "end_time": "10:30:00"},
            # Exactly 7 days ago -> included
            {"name": "CS-7D-AGO", "weekly_timeslot": "WT-OPEN", "session_date": "2026-11-29", "status": "Scheduled",
             "teacher_override": None, "start_time": "09:00:00", "end_time": "10:30:00"},
            # Yesterday morning -> included
            {"name": "CS-YEST-AM", "weekly_timeslot": "WT-OPEN", "session_date": "2026-12-05", "status": "Scheduled",
             "teacher_override": None, "start_time": "09:00:00", "end_time": "10:30:00"},
            # Yesterday afternoon -> included, sorts before yesterday morning
            {"name": "CS-YEST-PM", "weekly_timeslot": "WT-OPEN", "session_date": "2026-12-05", "status": "Scheduled",
             "teacher_override": None, "start_time": "14:00:00", "end_time": "15:30:00"},
            # Today 09:00 -> already started, included first
            {"name": "CS-TODAY-STARTED", "weekly_timeslot": "WT-OPEN", "session_date": "2026-12-06", "status": "Scheduled",
             "teacher_override": None, "start_time": "09:00:00", "end_time": "10:30:00"},
            # Today 14:00 -> has not started yet, excluded from past_7
            {"name": "CS-TODAY-LATER", "weekly_timeslot": "WT-OPEN", "session_date": "2026-12-06", "status": "Scheduled",
             "teacher_override": None, "start_time": "14:00:00", "end_time": "15:30:00"},
            # Cancelled within 7 days -> excluded
            {"name": "CS-CANCELLED", "weekly_timeslot": "WT-OPEN", "session_date": "2026-12-04", "status": "Cancelled",
             "teacher_override": None, "start_time": "09:00:00", "end_time": "10:30:00"},
            # Closed term within 7 days -> excluded
            {"name": "CS-CLOSED-TERM", "weekly_timeslot": "WT-CLOSED", "session_date": "2026-12-04", "status": "Scheduled",
             "teacher_override": None, "start_time": "10:00:00", "end_time": "11:30:00"},
        ]
        term_statuses = {"TERM-ACTIVE": "Active", "TERM-ARCHIVED": "Archived"}
        attendance = {
            "CS-TODAY-STARTED": [
                {"student": "S-1", "status": "To be started"},
                {"student": "S-2", "status": "Present"},
                {"student": "S-3", "status": "Leave"},
            ],
            "CS-YEST-PM": [
                {"student": "S-1", "status": "Present"},
                {"student": "S-2", "status": "Absent"},
            ],
            "CS-YEST-AM": [
                {"student": "S-1", "status": "To be started"},
                {"student": "S-2", "status": ""},
            ],
            "CS-7D-AGO": [],
        }

        patches = self._mock_sessions_env(
            now_dt=now_dt,
            timeslots=timeslots,
            sessions=sessions,
            term_statuses=term_statuses,
            attendance_by_session=attendance,
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        result = teacher_portal.get_teacher_sessions_data(view="past_7")
        ids = [item["id"] for item in result["items"]]
        self.assertEqual(ids, ["CS-TODAY-STARTED", "CS-YEST-PM", "CS-YEST-AM", "CS-7D-AGO"])

        by_id = {item["id"]: item for item in result["items"]}
        self.assertEqual(by_id["CS-TODAY-STARTED"]["unmarked_count"], 1)
        self.assertEqual(by_id["CS-TODAY-STARTED"]["student_count"], 2)
        self.assertEqual(by_id["CS-YEST-PM"]["unmarked_count"], 0)
        self.assertEqual(by_id["CS-YEST-AM"]["unmarked_count"], 2)

    def test_default_upcoming_view_excludes_closed_terms_and_cancelled_and_uses_brisbane_date(self):
        # 2026-12-06 00:30 Brisbane is still 2026-12-05 in UTC, must use Brisbane 2026-12-06
        now_dt = datetime(2026, 12, 6, 0, 30, tzinfo=BRISBANE)
        timeslots = [
            {"name": "WT-UPCOMING", "term": "TERM-UP", "course": "Anime", "campus": "Indooroopilly",
             "classroom": "R1", "teacher": "T-1", "day_of_week": "Sunday", "start_time": "14:00:00", "end_time": "15:30:00"},
            {"name": "WT-COMPLETED", "term": "TERM-DONE", "course": "Oil", "campus": "Indooroopilly",
             "classroom": "R2", "teacher": "T-1", "day_of_week": "Sunday", "start_time": "10:00:00", "end_time": "11:30:00"},
        ]
        sessions = [
            {"name": "CS-YEST", "weekly_timeslot": "WT-UPCOMING", "session_date": "2026-12-05", "status": "Scheduled",
             "teacher_override": None, "start_time": "14:00:00", "end_time": "15:30:00"},
            {"name": "CS-TODAY", "weekly_timeslot": "WT-UPCOMING", "session_date": "2026-12-06", "status": "Scheduled",
             "teacher_override": None, "start_time": "14:00:00", "end_time": "15:30:00"},
            {"name": "CS-CANCELLED", "weekly_timeslot": "WT-UPCOMING", "session_date": "2026-12-07", "status": "Cancelled",
             "teacher_override": None, "start_time": "14:00:00", "end_time": "15:30:00"},
            {"name": "CS-CLOSED", "weekly_timeslot": "WT-COMPLETED", "session_date": "2026-12-06", "status": "Scheduled",
             "teacher_override": None, "start_time": "10:00:00", "end_time": "11:30:00"},
        ]
        patches = self._mock_sessions_env(
            now_dt=now_dt,
            timeslots=timeslots,
            sessions=sessions,
            term_statuses={"TERM-UP": "Upcoming", "TERM-DONE": "Completed"},
            attendance_by_session={"CS-TODAY": [{"student": "S-1", "status": "To be started"}]},
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        result = teacher_portal.get_teacher_sessions_data()
        self.assertEqual([item["id"] for item in result["items"]], ["CS-TODAY"])
        self.assertEqual(result["items"][0]["unmarked_count"], 1)

    def test_edit_state_allows_today_and_past_7_days_in_open_term_and_blocks_outside_boundaries(self):
        today_date = frappe.utils.getdate("2026-12-06")

        for session_date, term_status in [
            ("2026-12-06", "Active"),
            ("2026-12-05", "Active"),
            ("2026-11-29", "Upcoming"),
        ]:
            editable, reason = teacher_portal._get_teacher_attendance_edit_state(
                {"session_date": session_date, "status": "Scheduled"},
                term_status=term_status,
                today_date=today_date,
            )
            self.assertTrue(editable, session_date)
            self.assertEqual(reason, "")

        cases = [
            ({"session_date": "2026-11-28", "status": "Scheduled"}, "Active", "7 days"),
            ({"session_date": "2026-12-07", "status": "Scheduled"}, "Active", "class day"),
            ({"session_date": "2026-12-05", "status": "Scheduled"}, "Archived", "closed"),
            ({"session_date": "2026-12-05", "status": "Scheduled"}, "Completed", "closed"),
            ({"session_date": "2026-12-05", "status": "Cancelled"}, "Active", "cancelled"),
        ]
        for session, term_status, expected_phrase in cases:
            editable, reason = teacher_portal._get_teacher_attendance_edit_state(
                session, term_status=term_status, today_date=today_date
            )
            self.assertFalse(editable)
            self.assertIn(expected_phrase, reason.lower())

    def test_session_detail_exposes_attendance_editability_and_unmarked_count(self):
        now_dt = datetime(2026, 12, 6, 17, 0, tzinfo=BRISBANE)
        fake_frappe = SimpleNamespace(
            db=SimpleNamespace(get_value=Mock(return_value="Active"), has_column=Mock(return_value=True)),
            get_all=Mock(return_value=[]),
            _dict=frappe._dict,
            throw=lambda message, *_args: (_ for _ in ()).throw(ValueError(message)),
            PermissionError=PermissionError,
        )
        with (
            patch.object(teacher_portal, "frappe", fake_frappe),
            patch.object(teacher_portal, "_require_teacher", return_value=self.teacher),
            patch.object(teacher_portal, "_brisbane_now", return_value=now_dt),
            patch.object(
                teacher_portal,
                "_get_owned_session",
                return_value={"name": "CS-OLD", "weekly_timeslot": "WT-1", "session_date": "2026-11-20", "status": "Scheduled"},
            ),
            patch.object(
                teacher_portal,
                "_get_timeslot",
                return_value={"name": "WT-1", "term": "TERM-1", "course": "Watercolour", "campus": "Sunnybank",
                              "classroom": "R1", "teacher": "T-1", "start_time": "09:00:00", "end_time": "10:30:00"},
            ),
            patch.object(
                teacher_portal,
                "_get_attendance_rows",
                return_value=[
                    {"name": "ATT-1", "student": "S-1", "status": "To be started", "creation": "2026-11-01"},
                    {"name": "ATT-2", "student": "S-2", "status": "Present", "creation": "2026-11-02"},
                ],
            ),
            patch.object(teacher_portal, "_get_student_map", return_value={}),
            patch.object(teacher_portal, "_get_parent_contact_map", return_value={}),
            patch.object(teacher_portal, "_get_photo_post_rows", return_value=[]),
            patch.object(teacher_portal, "_get_video_post_rows", return_value=[]),
            patch.object(teacher_portal, "_get_homework_rows", return_value=[]),
            patch.object(teacher_portal, "_get_attendance_status_options", return_value=["To be started", "Present", "Absent"]),
            patch.object(teacher_portal, "annotate_media"),
        ):
            detail = teacher_portal.get_teacher_session_detail_data("CS-OLD")

        self.assertFalse(detail["session"]["attendance_editable"])
        self.assertIn("7 days", detail["session"]["attendance_readonly_reason"].lower())
        self.assertEqual(detail["session"]["unmarked_count"], 1)

    def test_update_teacher_attendance_enforces_window_and_open_term_before_and_after_locks(self):
        now_dt = datetime(2026, 12, 6, 17, 0, tzinfo=BRISBANE)

        def run_update(*, preview_session, preview_slot, locked_session=None, locked_slot=None, locked_term_status="Active"):
            def get_value(doctype, key, fields=None, **_kwargs):
                if doctype == "Term":
                    return locked_term_status
                if doctype == teacher_portal.ATTENDANCE_DOCTYPE:
                    return frappe._dict(student="S-1", course_session=preview_session["name"])
                return None

            fake_frappe = SimpleNamespace(
                session=SimpleNamespace(user="lin@example.com"),
                db=SimpleNamespace(
                    get_value=Mock(side_effect=get_value),
                    sql=Mock(return_value=[("S-1",)]),
                    commit=Mock(),
                ),
                throw=lambda message, *_args: (_ for _ in ()).throw(ValueError(message)),
                PermissionError=PermissionError,
            )
            marked = []

            def fake_mark(**kwargs):
                s = locked_session or frappe._dict(preview_session)
                sl = locked_slot or frappe._dict(preview_slot)
                kwargs["validate_access"](
                    course_session=preview_session["name"],
                    attendance_row="ATT-1",
                    session=s,
                    slot=sl,
                    row=None,
                )
                kwargs["validate_access"](
                    course_session=preview_session["name"],
                    attendance_row="ATT-1",
                    session=s,
                    slot=sl,
                    row=frappe._dict(status="Present", comments=""),
                )
                marked.append((kwargs["attendance_row"], kwargs["status"]))

            with (
                patch.object(teacher_portal, "frappe", fake_frappe),
                patch.object(teacher_portal, "reject_support_view_write"),
                patch.object(teacher_portal, "_require_teacher", return_value=self.teacher),
                patch.object(teacher_portal, "_brisbane_now", return_value=now_dt),
                patch.object(teacher_portal, "_get_request_json", return_value={}),
                patch.object(teacher_portal, "_get_owned_session", return_value=preview_session),
                patch.object(teacher_portal, "_get_timeslot", return_value=preview_slot),
                patch.object(teacher_portal, "update_attendance_status", side_effect=fake_mark),
                patch.object(teacher_portal, "get_teacher_session_detail_data", return_value={"ok": True}),
            ):
                teacher_portal.update_teacher_attendance_data(
                    preview_session["name"],
                    [{"row_id": "ATT-1", "status": "Absent", "comments": "Corrected after class"}],
                )
            return marked, fake_frappe

        # 1. Valid 3-day-old session in Active term (correcting Present -> Absent) succeeds
        marked, fake_frappe = run_update(
            preview_session={"name": "CS-OK", "weekly_timeslot": "WT-1", "session_date": "2026-12-03", "status": "Scheduled"},
            preview_slot={"name": "WT-1", "term": "TERM-1", "teacher": "T-1"},
        )
        self.assertEqual(marked, [("ATT-1", "Absent")])
        fake_frappe.db.commit.assert_called_once()

        # 2. Expired 8-day-old session rejected before acquiring Student lock
        with self.assertRaisesRegex(ValueError, "7 days"):
            run_update(
                preview_session={"name": "CS-OLD", "weekly_timeslot": "WT-1", "session_date": "2026-11-28", "status": "Scheduled"},
                preview_slot={"name": "WT-1", "term": "TERM-1", "teacher": "T-1"},
            )

        # 3. Future session rejected before acquiring Student lock
        with self.assertRaisesRegex(ValueError, "class day"):
            run_update(
                preview_session={"name": "CS-FUT", "weekly_timeslot": "WT-1", "session_date": "2026-12-07", "status": "Scheduled"},
                preview_slot={"name": "WT-1", "term": "TERM-1", "teacher": "T-1"},
            )

        # 4. Concurrent term closure while waiting on lock is caught inside validate_access
        def get_value_closed_after_preview(doctype, key, fields=None, **_kwargs):
            if doctype == "Term":
                get_value_closed_after_preview.calls += 1
                return "Active" if get_value_closed_after_preview.calls == 1 else "Archived"
            if doctype == teacher_portal.ATTENDANCE_DOCTYPE:
                return frappe._dict(student="S-1", course_session="CS-RACE")
            return None

        get_value_closed_after_preview.calls = 0
        fake_frappe = SimpleNamespace(
            session=SimpleNamespace(user="lin@example.com"),
            db=SimpleNamespace(
                get_value=Mock(side_effect=get_value_closed_after_preview),
                sql=Mock(return_value=[("S-1",)]),
                commit=Mock(),
            ),
            throw=lambda message, *_args: (_ for _ in ()).throw(ValueError(message)),
            PermissionError=PermissionError,
        )

        def invoke_locked_access(**kwargs):
            kwargs["validate_access"](
                course_session="CS-RACE",
                attendance_row="ATT-1",
                session=frappe._dict(name="CS-RACE", session_date="2026-12-05", status="Scheduled", teacher_override=None),
                slot=frappe._dict(name="WT-1", term="TERM-1", teacher="T-1"),
                row=None,
            )

        with (
            patch.object(teacher_portal, "frappe", fake_frappe),
            patch.object(teacher_portal, "reject_support_view_write"),
            patch.object(teacher_portal, "_require_teacher", return_value=self.teacher),
            patch.object(teacher_portal, "_brisbane_now", return_value=now_dt),
            patch.object(teacher_portal, "_get_request_json", return_value={}),
            patch.object(
                teacher_portal,
                "_get_owned_session",
                return_value={"name": "CS-RACE", "weekly_timeslot": "WT-1", "session_date": "2026-12-05", "status": "Scheduled"},
            ),
            patch.object(teacher_portal, "_get_timeslot", return_value={"name": "WT-1", "term": "TERM-1", "teacher": "T-1"}),
            patch.object(teacher_portal, "update_attendance_status", side_effect=invoke_locked_access),
        ):
            with self.assertRaisesRegex(ValueError, "closed"):
                teacher_portal.update_teacher_attendance_data(
                    "CS-RACE",
                    [{"row_id": "ATT-1", "status": "Present"}],
                )
        fake_frappe.db.commit.assert_not_called()
