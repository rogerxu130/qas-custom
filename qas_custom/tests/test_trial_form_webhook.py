"""HTTP and MariaDB integration tests for an isolated, disposable Frappe site.

Requires a migrated QAS site with ERPNext and a Company, Redis, and the site
setting qas_inquiry_attribution_test_site=1. The webhook commits real fixtures.
"""

import json
import multiprocessing
import os
from contextlib import contextmanager, nullcontext
from datetime import date, datetime
from unittest import TestCase, skipUnless
from unittest.mock import patch

import frappe
from frappe.utils.background_jobs import create_job_id, get_queue
from frappe.utils.redis_wrapper import RedisWrapper
from redis.exceptions import ConnectionError as RedisConnectionError
from werkzeug.test import Client
from werkzeug.wrappers import Response

from qas_custom.modules.inquiry import attribution
from qas_custom.services import inquiry, marketing_notifications, trial_invoice

SITE = os.environ.get("QAS_ATTRIBUTION_TEST_SITE")
DIRECT = "trial_form_webhook_create"
MAKE = "inquiry_webhook_create"
METHOD_URL = "/api/method/qas_custom.api.inquiry."
DIRECT_SECRET = "local-trial-fixture"
MAKE_SECRET = "local-make-fixture"
PREVIOUS_SECRET = "local-previous-fixture"
TRIAL_DATE = date(2099, 3, 30)
CAMPUS = "Fixture Campus"
COURSE = "Fixture Drawing"
TIMESLOT = "fixture-attribution-timeslot"
SESSION = "fixture-attribution-session"
TERM = "Fixture Attribution Term"
CREATED_AT = "2099-01-02 10:11:12"
FORM_NAME = f"{CAMPUS} - {COURSE}"
CLASS_SESSION = f"{TRIAL_DATE:%A} 10:00 - 11:00"


def _email(entry):
	return f"trial-attribution-{entry}@example.com"


def direct_payload(entry):
	return {
		"__submission": {
			"id": entry, "form_id": 5, "serial_number": entry, "created_at": CREATED_AT,
			"updated_at": CREATED_AT, "source_url": "https://example.com/trial",
			"ip": "192.0.2.1", "browser": "fixture",
		},
		"formname": FORM_NAME, "class_session": CLASS_SESSION, "trialclassdate": TRIAL_DATE.isoformat(),
		"parent_name": {"first_name": "Test", "last_name": "Parent"},
		"student_name": {"first_name": "Test", "last_name": f"Student {entry}"},
		"student_dob": "2017-03-02", "email": _email(entry), "phone": "0400000000",
		"submission_time": "02/01/2099 10:11:12", "input_radio": "YouTube",
		"description": "Test special needs", "specialrequest": "Yes", "referedbysomeone": "No",
		"_fluentform_5_fluentformnonce": "fixture", "ip": "192.0.2.1", "nonce": "fixture",
		"_wp_http_referer": "/trial-class-request/", "honeypot": "fixture",
		"external_submission_id": "ignored",
		**dict.fromkeys(attribution.FIELD_MAP, ""),
		"gclid": "TEST123", "utm_source": "google", "utm_medium": "cpc",
	}


def make_payload(entry):
	# Exact body keys from the 2026-12-21 Make mapping.
	return {
		"email": _email(entry), "phone": "0400000000", "source": "Fluent Form",
		"form_id": "5", "formname": FORM_NAME, "created_at": CREATED_AT,
		"source_url": "https://example.com/trial", "updated_at": CREATED_AT,
		"parent_name": "Test Parent", "student_dob": "2017-03-02", "inquiry_type": "Trial Lesson",
		"student_name": f"Test Student {entry}", "submitted_at": CREATED_AT, "class_session": CLASS_SESSION,
		"serial_number": str(entry), "special_needs": "Test special needs", "submission_id": str(entry),
		"trialclassdate": TRIAL_DATE.isoformat(), "referral_source": "YouTube",
	}


@contextmanager
def site_connection(site=SITE):
	frappe.init(site=site)
	frappe.connect()
	try:
		yield
	finally:
		frappe.destroy()


def send(site, endpoint, payload, secret=None, method="POST"):
	from frappe.app import application

	headers = {"X-Frappe-Site-Name": site}
	if secret is not None:
		headers["X-QAS-Webhook-Secret"] = secret
	return Client(application, Response).open(METHOD_URL + endpoint, method=method, json=payload, headers=headers)


def _worker(site, endpoint, entries, lock_unavailable, start, after_read, results):
	lock = RedisWrapper.lock
	read = inquiry._get_existing_webhook_inquiry
	reads = 0

	def lock_call(cache, name, *args, **kwargs):
		if lock_unavailable and name.startswith("qas-trial-intake:"):
			raise RedisConnectionError("test: submission lock unavailable")
		return lock(cache, name, *args, **kwargs)

	def read_at_same_time(key):
		nonlocal reads
		existing = read(key)
		reads += 1
		if reads == 1:
			after_read.wait(timeout=15)
		return existing

	with patch.object(RedisWrapper, "lock", lock_call), (
		patch.object(inquiry, "_get_existing_webhook_inquiry", read_at_same_time)
		if lock_unavailable else nullcontext()
	):
		for entry in entries:
			reads = 0
			start.wait(timeout=20)
			if endpoint == DIRECT:
				response = send(site, endpoint, direct_payload(entry), DIRECT_SECRET)
			else:
				response = send(site, endpoint, make_payload(entry), MAKE_SECRET)
			body = response.json or {}
			results.put((entry, response.status_code, body.get("message"), body.get("exc_type")))


@skipUnless(SITE, "Requires a disposable QAS integration site")
class TestTrialFormWebhook(TestCase):
	@classmethod
	def setUpClass(cls):
		with site_connection():
			if not frappe.conf.get("qas_inquiry_attribution_test_site"):
				raise RuntimeError("Use a disposable site explicitly configured for this test suite.")
			cls._create_schedule()
			frappe.db.set_single_value("Marketing Notification Settings", "enabled", 1)
			frappe.db.set_single_value("Marketing Notification Settings", "recipient", "marketing@example.com")
			frappe.db.commit()

	@staticmethod
	def _create_schedule():
		def seed(doctype, name, **fields):
			if not frappe.db.exists(doctype, name):
				frappe.get_doc(doctype=doctype, name=name, **fields).db_insert()

		item = "Trial Attribution Test Fee"
		if not frappe.db.exists("Item", item):
			frappe.get_doc(
				doctype="Item", item_code=item, item_name=item, is_stock_item=0, stock_uom="Nos",
				item_group=frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
			).insert()
		seed("Campus", CAMPUS, campus_name=CAMPUS, status="Active")
		seed("Course", COURSE, course_name=COURSE, duration_mins=60, status="Active",
		     pay_as_you_go_fee=80, full_term_fee=500, total_session_per_term=10, invoice_item=item)
		seed("Term", TERM, term_name=TERM, start_date=TRIAL_DATE, end_date="2099-06-30", status="Active")
		seed("Weekly Timeslot", TIMESLOT, campus=CAMPUS, course=COURSE, term=TERM, status="Active",
		     day_of_week=TRIAL_DATE.strftime("%A"), class_language="English", start_time="10:00", end_time="11:00")
		frappe.db.set_value("Weekly Timeslot", TIMESLOT, "term", TERM)
		seed("Course Sessions", SESSION, weekly_timeslot=TIMESLOT, session_date=TRIAL_DATE,
		     status="Scheduled", start_time="10:00", end_time="11:00")

	def _send(self, endpoint, entry, payload=None):
		if endpoint == DIRECT:
			response = send(SITE, endpoint, payload or direct_payload(entry), DIRECT_SECRET)
		else:
			response = send(SITE, endpoint, payload or make_payload(entry), MAKE_SECRET)
		self.assertEqual(response.status_code, 200, (response.json or {}).get("exception"))
		return response.json["message"]

	def _counts(self):
		return tuple(
			frappe.db.count(doctype)
			for doctype in ("Inquiry", "Parent", "Student", "Marketing Trial Notification", "Class Attendance Entry")
		)

	def _assert_one(self, entry):
		self.assertEqual(frappe.db.count("Inquiry", {"external_submission_id": f"fluent_form:5:{entry}"}), 1)
		parents = frappe.get_all("Parent", {"linked_user": _email(entry)}, pluck="name")
		self.assertEqual(len(parents), 1)
		self.assertEqual(frappe.db.count("Student", {"guardian": parents[0]}), 1)

	def test_entry_514_fields_full_special_needs_and_sanitized_raw(self):
		payload = direct_payload(514)
		payload["description"] = "x" * 501
		payload["__submission"]["source_url"] = "https://example.com/" + "x" * 280
		payload["input_radio"] = "cHaTgBt"
		payload["utm_content"] = '  "quoted" 😀\n  ' + "A" * 201
		result = self._send(DIRECT, 514, payload)
		with site_connection():
			doc = frappe.get_doc("Inquiry", result["inquiry"])
			self.assertEqual(doc.external_submission_id, "fluent_form:5:514")
			self.assertEqual(doc.external_submitted_at, datetime.fromisoformat(CREATED_AT))
			self.assertEqual((doc.contact_name, doc.submitted_student_name), ("Test Parent", "Test Student 514"))
			self.assertEqual(doc.current_appointment_date, TRIAL_DATE)
			self.assertEqual(doc.course_session, SESSION)
			self.assertEqual(doc.status, "Booked")
			self.assertEqual(doc.channel, "Google Ads")
			self.assertEqual(doc.gclid, "TEST123")
			self.assertEqual(doc.utm_content, '"quoted" 😀  ' + "A" * 188)
			self.assertEqual(doc.referral_source, "ChatGPT")
			self.assertEqual(doc.source_url, payload["__submission"]["source_url"][:140])
			self.assertEqual(len(doc.special_needs), 500)
			self.assertTrue(doc.special_needs.endswith("… [truncated]"))
			self.assertEqual(frappe.db.get_value("Student", doc.student, "teaching_notes"), doc.special_needs)
			raw = json.loads(doc.raw_webhook_payload)
			self.assertEqual(raw["description"], payload["description"])
			self.assertEqual(raw["referral_source"], "cHaTgBt")
			self.assertEqual(raw["source_url"], payload["__submission"]["source_url"])
			self.assertFalse(set(raw) & (attribution.FIELD_MAP.keys() | {
				"ip", "nonce", "__submission", "_fluentform_5_fluentformnonce", "honeypot", "_wp_http_referer",
			}))
			from qas_custom.services.google_conversion_sync import _extract_click_ids

			self.assertEqual(_extract_click_ids(doc.raw_webhook_payload), dict.fromkeys(("gclid", "gbraid", "wbraid"), ""))
			self.assertIn(create_job_id(f"trial-invoice:{doc.name}"), get_queue("short").get_job_ids())

	def test_referral_waits_for_verification_and_then_creates_discounted_invoice(self):
		from qas_custom.modules.trial_referrals import trial_referral_discount_amount
		from qas_custom.services.school_admin import verify_school_admin_trial_referral_data

		referrer = self._send(MAKE, 523)
		payload = direct_payload(524)
		payload.update(referedbysomeone="Yes", input_text_1="Test Referring Parent")
		result = self._send(DIRECT, 524, payload)
		with site_connection():
			ordinary = trial_invoice.create_trial_invoice_job(referrer["inquiry"])
			self.assertEqual(ordinary["trial_invoice_status"], "linked", ordinary)
			doc = frappe.get_doc("Inquiry", result["inquiry"])
			self.assertEqual(doc.referral_detail, "Test Referring Parent")
			self.assertEqual(doc.status, "Needs Review")
			self.assertEqual(doc.referral_status, "Pending Verification")
			self.assertFalse(trial_invoice._find_inquiry_invoice(doc.name))
			self.assertNotIn(create_job_id(f"trial-invoice:{doc.name}"), get_queue("short").get_job_ids())
			referring_parent = frappe.db.get_value("Inquiry", referrer["inquiry"], "parent")
			verified = verify_school_admin_trial_referral_data(doc.name, referring_parent)["trial_invoice"]
			self.assertEqual(verified["trial_invoice_status"], "linked", verified)
			doc.reload()
			self.assertEqual(doc.status, "Booked")
			self.assertEqual(doc.referral_status, "Verified")
			price = frappe.db.get_value("Sales Invoice", ordinary["trial_invoice"], "grand_total")
			discounted = frappe.db.get_value("Sales Invoice", verified["trial_invoice"], "grand_total")
			self.assertAlmostEqual(float(price) - float(discounted), trial_referral_discount_amount())

	def test_missing_description_clears_student_notes(self):
		entry = 521
		first = self._send(DIRECT, entry)
		payload = direct_payload(entry)
		payload["__submission"]["id"] = entry + 1
		del payload["description"]
		second = self._send(DIRECT, entry + 1, payload)
		with site_connection():
			student = frappe.db.get_value("Inquiry", first["inquiry"], "student")
			self.assertEqual(frappe.db.get_value("Inquiry", second["inquiry"], "student"), student)
			self.assertFalse(frappe.db.get_value("Student", student, "teaching_notes"))

	def test_attribution_exception_preserves_booking(self):
		with patch.object(attribution, "classify_channel", side_effect=ValueError("test")):
			result = self._send(DIRECT, 515)
		with site_connection():
			self.assertFalse(frappe.db.get_value("Inquiry", result["inquiry"], "channel"))
			self.assertEqual(result["inquiry_status"], "Booked")

	def test_direct_auth_and_metadata_rejections(self):
		with site_connection():
			before = self._counts()
		payload = direct_payload(516)
		for secret in (None, "wrong", MAKE_SECRET, PREVIOUS_SECRET):
			with self.subTest(secret=secret):
				response = send(SITE, DIRECT, {**payload, "webhook_token": DIRECT_SECRET}, secret)
				self.assertEqual(response.status_code, 403)
		response = send(SITE, DIRECT, payload, DIRECT_SECRET, method="GET")
		self.assertEqual(response.status_code, 403)
		for metadata in (None, [], {}, {"form_id": 7, "id": 516}, {"form_id": 5, "id": ""}):
			response = send(SITE, DIRECT, {**payload, "__submission": metadata}, DIRECT_SECRET)
			self.assertEqual(response.status_code, 417)
		with site_connection():
			self.assertEqual(self._counts(), before)

	def test_make_accepts_previous_secret_and_logs_daily(self):
		with patch("frappe.log_error", wraps=frappe.log_error) as log:
			payload = make_payload(517)
			for _ in range(2):
				response = send(SITE, MAKE, payload, PREVIOUS_SECRET)
				self.assertEqual(response.status_code, 200, (response.json or {}).get("exception"))
			uses = [call for call in log.call_args_list if call.kwargs.get("title") == "Previous inquiry webhook secret used"]
			self.assertEqual(len(uses), 1)
			self.assertIn(MAKE, uses[0].kwargs["message"])
			self.assertNotIn(PREVIOUS_SECRET, uses[0].kwargs["message"])

	def test_make_then_direct_enriches_once_without_side_effects(self):
		payload = make_payload(518)
		payload["source_url"] = "https://example.com/" + "x" * 280
		original = self._send(MAKE, 518, payload)
		name = original["inquiry"]
		with site_connection():
			before = frappe.get_doc("Inquiry", name)
			self.assertEqual(before.source_url, payload["source_url"][:140])
			self.assertFalse(before.channel)
			counts = self._counts()
			jobs = get_queue("short").get_job_ids()

		duplicate = self._send(DIRECT, 518)
		self.assertTrue(duplicate["duplicate"])
		self.assertEqual(duplicate["inquiry"], name)
		second = direct_payload(518)
		second.update(gclid="", utm_campaign="gbp-post", utm_medium="organic")
		self.assertTrue(self._send(DIRECT, 518, second)["duplicate"])
		with site_connection():
			after = frappe.get_doc("Inquiry", name)
			self.assertEqual(after.channel, "Google Ads")
			self.assertEqual(after.modified, before.modified)
			self.assertEqual(after.raw_webhook_payload, before.raw_webhook_payload)
			self.assertEqual(self._counts(), counts)
			self.assertEqual(get_queue("short").get_job_ids(), jobs)
			self._assert_one(518)

	def test_direct_then_make_preserves_source(self):
		direct = self._send(DIRECT, 519)
		make = self._send(MAKE, 519)
		self.assertTrue(make["duplicate"])
		self.assertEqual(direct["inquiry"], make["inquiry"])
		with site_connection():
			self._assert_one(519)
			self.assertEqual(frappe.db.get_value("Inquiry", make["inquiry"], "channel"), "Google Ads")

	def test_failure_after_inquiry_insert_rolls_back_and_retry_succeeds(self):
		with site_connection():
			before = self._counts()
			jobs = get_queue("short").get_job_ids()
		with patch.object(marketing_notifications, "record_webhook_trial", side_effect=RuntimeError("test failure")):
			response = send(SITE, DIRECT, direct_payload(520), DIRECT_SECRET)
		self.assertEqual(response.status_code, 500)
		with site_connection():
			self.assertEqual(self._counts(), before)
			self.assertEqual(get_queue("short").get_job_ids(), jobs)
			self.assertFalse(frappe.db.exists("User", _email(520)))
		self.assertEqual(self._send(DIRECT, 520)["status"], "created")

	def test_concurrent_deliveries(self):
		self._assert_concurrent(range(600, 620), lock_unavailable=False)

	def test_concurrent_deliveries_without_redis_lock(self):
		self._assert_concurrent(range(620, 640), lock_unavailable=True)

	def _assert_concurrent(self, entries, lock_unavailable):
		ctx = multiprocessing.get_context("spawn")
		start, after_read = ctx.Barrier(2), ctx.Barrier(2)
		results = ctx.Queue()
		workers = [
			ctx.Process(target=_worker, args=(SITE, endpoint, entries, lock_unavailable, start, after_read, results))
			for endpoint in (MAKE, DIRECT)
		]
		for worker in workers:
			worker.start()
		try:
			responses = {entry: [] for entry in entries}
			for _ in range(2 * len(entries)):
				entry, status, message, exc_type = results.get(timeout=30)
				responses[entry].append((status, message, exc_type))
			for worker in workers:
				worker.join(10)
				self.assertEqual(worker.exitcode, 0)
			with site_connection():
				for entry, pair in responses.items():
					with self.subTest(entry=entry, lock_unavailable=lock_unavailable):
						self.assertEqual([status for status, _, _ in pair], [200, 200], pair)
						self.assertCountEqual([message["status"] for _, message, _ in pair], ["created", "duplicate"])
						self.assertEqual(pair[0][1]["inquiry"], pair[1][1]["inquiry"])
						self._assert_one(entry)
						self.assertEqual(frappe.db.get_value("Inquiry", pair[0][1]["inquiry"], "channel"), "Google Ads")
		finally:
			for worker in workers:
				if worker.is_alive():
					worker.terminate()
					worker.join()
