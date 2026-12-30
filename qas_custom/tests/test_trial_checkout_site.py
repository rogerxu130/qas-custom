"""Pay-first website form, end to end on the disposable site of test_trial_form_webhook.

Real HTTP entry points, accounting, emails (queued, muted) and background jobs.
Only the outgoing Stripe and Meta requests are replaced.
"""

import hashlib
import hmac
import json
import time
from contextlib import contextmanager
from datetime import timedelta
from io import BytesIO
from threading import Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import frappe
from frappe.desk.query_report import run as run_report
from frappe.utils import add_to_date, now_datetime
from frappe.utils.background_jobs import get_queue
from rq import SimpleWorker
from werkzeug.test import Client
from werkzeug.wrappers import Response

from qas_custom.modules.notifications import commands as notification_commands
from qas_custom.services import meta_conversions, stripe_trial_payments, trial_checkout
from qas_custom.tests import test_trial_form_webhook as base
from qas_custom.tests.test_trial_form_webhook import CAMPUS, COURSE, DIRECT, DIRECT_SECRET, SESSION, SITE, TIMESLOT, TRIAL_DATE, send, site_connection

FORM = "77"
KEY = "k" * 32
WEBHOOK_SECRET = "whsec_" + "local_fixture"
SUCCESS = "https://example.com/start/confirmed/"
CANCEL = "https://example.com/start/payment-incomplete/"
ENTRY = "/api/method/qas_custom.api.trial_checkout.start"
ROOM = "Fixture Pay First Room"
FBC = "fb.1.1766900000000.fixtureClick"


class FakeStripe:
	def __init__(self):
		self.sessions, self.created, self.expired = {}, [], []

	def __call__(self, config, method, path, data=None, idempotency_key=None):
		if path.endswith("/expire"):
			session = self.sessions[path.split("/")[-2]]
			session["status"] = "expired"
			self.expired.append(session["id"])
		elif method == "POST":
			session_id = "cs_" + frappe.generate_hash(length=12)
			session = self.sessions[session_id] = {
				"id": session_id, "url": "https://checkout.stripe.com/c/" + session_id, "status": "open",
				"payment_status": "unpaid", "livemode": True, "currency": "aud",
				"amount_total": data["line_items[0][price_data][unit_amount]"],
				"client_reference_id": data["client_reference_id"],
				"metadata": {"qas_attempt": data["metadata[qas_attempt]"], "qas_invoice": data["metadata[qas_invoice]"]},
			}
			self.created.append(data)
		else:
			# Sessions of earlier tests have expired by now.
			session = self.sessions.get(path.split("/")[-1], {"status": "expired"})
		return dict(session)

	def pay(self, session_id):
		self.sessions[session_id].update(
			status="complete", payment_status="paid", payment_intent="pi_" + frappe.generate_hash(length=12)
		)


class FakeMeta:
	def __init__(self):
		self.sent, self.status = [], 200

	def __call__(self, url, data=None, timeout=None):
		self.sent.append((url, data))
		response = type("Reply", (), {})()
		response.status_code = self.status
		response.json = lambda: {"events_received": 1} if self.status == 200 else {"error": {"code": 190}}
		return response


@skipUnless(SITE, "Requires a disposable QAS integration site")
class TestTrialCheckoutSite(TestCase):
	entry = 9000

	@classmethod
	def setUpClass(cls):
		with site_connection():
			if not frappe.conf.get("qas_inquiry_attribution_test_site"):
				raise RuntimeError("Use a disposable site explicitly configured for this test suite.")
			frappe.set_user("Administrator")
			base.TestTrialFormWebhook._create_schedule()
			if not frappe.db.exists("Classroom", ROOM):
				frappe.get_doc(doctype="Classroom", name=ROOM, classroom_name=ROOM, campus=CAMPUS, capacity=500).db_insert()
			frappe.db.set_value("Weekly Timeslot", TIMESLOT, "classroom", ROOM)
			frappe.db.set_value("Campus", CAMPUS, {"parking_info": "Fixture parking downstairs.", "address": "1 Fixture Street"})
			company = frappe.db.get_value("Company", {}, "name")
			account = frappe.db.get_value("Account", {"account_name": "Stripe Fixture", "company": company}, "name")
			if not account:
				parent = frappe.db.get_value("Account", {"company": company, "account_type": "Bank", "is_group": 1}, "name")
				account = frappe.get_doc(
					doctype="Account", account_name="Stripe Fixture", company=company, parent_account=parent,
					account_type="Bank", account_currency="AUD",
				).insert().name
			invoice_settings = frappe.get_single("QAS Invoice Settings")
			invoice_settings.update({"school_email": "school@example.com", "school_phone": "0400000001"})
			invoice_settings.save()
			if not frappe.db.exists("Email Account", {"default_outgoing": 1}):
				frappe.get_doc(
					doctype="Email Account", email_account_name="Fixture", email_id="school@example.com",
					enable_outgoing=1, default_outgoing=1, smtp_server="localhost", no_smtp_authentication=1,
				).db_insert()
			stripe = frappe.get_single("QAS Stripe Settings")
			stripe.update({
				"enabled": 1, "mode": "Live", "company": company, "clearing_account": account,
				"mode_of_payment": frappe.db.get_value("Mode of Payment", {}, "name"),
				"live_secret_key": "sk_" + "live_" + "local_fixture", "live_webhook_secret": WEBHOOK_SECRET,
			})
			stripe.save()
			settings = frappe.get_single("QAS Trial Form Settings")
			settings.update({"meta_enabled": 1, "meta_access_token": "local-meta-fixture", "meta_test_event_code": "", "reminder_enabled": 1})
			settings.set("routes", [{"form_id": FORM, "enabled": 1, "send_to_meta": 1, "success_url": SUCCESS, "cancel_url": CANCEL}])
			settings.save()
			frappe.db.commit()

	def setUp(self):
		self.stripe, self.meta = FakeStripe(), FakeMeta()
		for target, name, value in (
			(stripe_trial_payments, "stripe_request", self.stripe), (meta_conversions.requests, "post", self.meta),
			(notification_commands, "get_pdf", lambda *args, **kwargs: blank_pdf()),
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)
		with self.site():
			frappe.cache.delete_keys("rl:")
			get_queue("short").empty()
			get_queue("default").empty()

	@contextmanager
	def site(self, user="Administrator"):
		with site_connection():
			frappe.set_user(user)
			yield
			frappe.db.commit()

	def payload(self, **changes):
		type(self).entry = max(self.entry, int(time.time() * 10) % 10**9) + 1
		entry = self.entry
		payload = base.direct_payload(entry)
		payload["__submission"].update(form_id=int(FORM), source_url="https://example.com/start/book/kids/?fbclid=x")
		payload.update(pay_key=KEY, fbp="fb.1.1766900000000.123456", fbc=FBC, gclid="", utm_source="facebook", utm_medium="paid_social")
		payload["student_dob"] = "2017-03-02"
		payload.update(changes)
		return entry, payload

	def submit(self, **changes):
		entry, payload = self.payload(**changes)
		response = send(SITE, DIRECT, payload, DIRECT_SECRET)
		self.assertEqual(response.status_code, 200, (response.json or {}).get("exception"))
		return entry, response.json["message"]["inquiry"]

	def open(self, entry=None, key=KEY, **query):
		query = query or {"form": FORM, "sid": entry, "pay_key": key}
		headers = {"X-Frappe-Site-Name": SITE, "User-Agent": "Fixture Browser"}
		return Client(frappe_app(), Response).get(ENTRY, query_string=query, headers=headers)

	def checkout(self, entry):
		response = self.open(entry)
		self.assertEqual(response.status_code, 303, response.text)
		self.assertTrue(response.location.startswith("https://checkout.stripe.com/"), response.location)
		return response.location.rsplit("/", 1)[-1]

	def stripe_webhook(self, session_id):
		body = json.dumps({
			"id": "evt_" + session_id, "type": "checkout.session.completed", "livemode": True,
			"data": {"object": {"id": session_id}},
		}).encode()
		stamp = str(int(time.time()))
		signature = hmac.new(WEBHOOK_SECRET.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
		return Client(frappe_app(), Response).post(
			"/api/method/qas_custom.api.stripe_trial_payments.receive_webhook", data=body,
			headers={"X-Frappe-Site-Name": SITE, "Stripe-Signature": f"t={stamp},v1={signature}", "Content-Type": "application/json"},
		)

	def pay(self, session_id):
		self.stripe.pay(session_id)
		response = self.stripe_webhook(session_id)
		self.assertEqual(response.status_code, 200, response.text)
		self.work()

	def work(self):
		with site_connection():
			queues = [get_queue("short"), get_queue("default")]
			connection = queues[0].connection
		SimpleWorker(queues, connection=connection).work(burst=True, logging_level="CRITICAL")
		with site_connection():
			for queue in queues:
				failed = queue.failed_job_registry
				problems = [queue.fetch_job(job).exc_info for job in failed.get_job_ids()]
				for job in failed.get_job_ids():
					failed.remove(job, delete_job=True)
				self.assertFalse(problems, "\n".join(map(str, problems)))

	def inquiry(self, name):
		return frappe.get_doc("Inquiry", name)

	def attendance(self, name):
		return frappe.db.count("Class Attendance Entry", {"source_doctype": "Inquiry", "source_document": name, "status": ["!=", "Cancelled"]})

	def emails(self, entry):
		"""Subjects and decoded bodies of every email queued for this family."""
		from email import message_from_string

		result = []
		for name in frappe.get_all("Email Queue Recipient", {"recipient": base._email(entry)}, pluck="parent", order_by="creation asc"):
			message = message_from_string(frappe.db.get_value("Email Queue", name, "message"))
			subject = str(__import__("email.header", fromlist=["x"]).make_header(__import__("email.header", fromlist=["x"]).decode_header(message["Subject"])))
			body = "".join(
				part.get_payload(decode=True).decode() for part in message.walk() if part.get_content_type() == "text/html"
			)
			result.append((subject.replace("\n", ""), body))
		return result

	# --- main journey -----------------------------------------------------

	def test_submission_payment_booking_and_return(self):
		entry, name = self.submit()
		self.work()
		with self.site():
			doc = self.inquiry(name)
			self.assertEqual((doc.status, doc.course_session, doc.requested_course_session), ("Awaiting Payment", None, SESSION))
			self.assertEqual((doc.inquiry_type, doc.external_form_id, doc.payment_pending), ("Trial Lesson", FORM, 1))
			self.assertEqual((doc.channel, doc.meta_fbc), ("Meta Ads", FBC))
			self.assertFalse(doc.trial_invoice)
			self.assertEqual(self.attendance(name), 0)
			self.assertNotIn(KEY, frappe.as_json(doc.as_dict()))
			self.assertEqual(self.emails(entry), [])

		wrong = self.open(entry, key="w" * 32)
		self.assertEqual(wrong.status_code, 200)
		self.assertIn("Preparing your payment", wrong.text)
		last = self.open(form=FORM, sid=entry, pay_key="w" * 32, n=10)
		self.assertIn("We’ve received your booking request.", last.text)
		self.assertNotIn("http-equiv=\"refresh\"", last.text)
		for page in (wrong.text, last.text):
			for private in ("Test Parent", base._email(entry), "Student", COURSE, name):
				self.assertNotIn(private, page)
		self.assertEqual(wrong.headers["Cache-Control"], "no-store")

		first = self.checkout(entry)
		self.assertEqual(self.checkout(entry), first)
		self.assertEqual(len(self.stripe.created), 1)
		sent = self.stripe.created[0]
		with self.site():
			doc = self.inquiry(name)
			attempt = frappe.get_doc("QAS Stripe Payment", {"invoice": doc.trial_invoice})
			self.assertEqual(frappe.db.count("Sales Invoice", {"source_document": name}), 1)
			self.assertEqual((doc.payment_client_user_agent, bool(doc.payment_client_ip)), ("Fixture Browser", True))
			self.assertEqual((doc.status, self.attendance(name)), ("Awaiting Payment", 0))
			self.assertEqual(sent["line_items[0][price_data][unit_amount]"], 8000)
			self.assertEqual(sent["success_url"], f"{SUCCESS}?eid={attempt.name}&value=80.00")
			self.assertEqual(sent["cancel_url"], CANCEL)
			token = parse_qs(urlsplit(trial_checkout.link_url(name)).query)["t"][0]
			self.assertFalse(any(private in frappe.as_json(sent) for private in ("Test Parent", "@example.com")))
		self.work()
		with self.site():
			self.assertEqual(self.emails(entry), [], "The invoice must not be emailed")
		self.assertEqual(self.open(t=token).location, "https://checkout.stripe.com/c/" + first)
		self.assertEqual(self.open(t=token[:-1] + "x").status_code, 200)

		self.pay(first)
		self.assertEqual(self.stripe_webhook(first).status_code, 200)
		self.work()
		with self.site():
			doc = self.inquiry(name)
			self.assertEqual((doc.status, doc.course_session, doc.payment_pending), ("Booked", SESSION, 0))
			self.assertTrue(doc.payment_completed_at)
			self.assertEqual(self.attendance(name), 1)
			self.assertEqual(frappe.db.get_value("Sales Invoice", doc.trial_invoice, "outstanding_amount"), 0)
			self.assertEqual(frappe.db.count("Payment Entry Reference", {"reference_name": doc.trial_invoice, "docstatus": 1}), 1)
			mails = self.emails(entry)
			booked = [body for subject, body in mails if subject.startswith("Trial Class Booked")]
			self.assertEqual(len(booked), 1, [subject for subject, _ in mails])
			for text in ("Amount paid", "$80.00", "Fixture parking downstairs.", "48 hours before", "1 Fixture Street"):
				self.assertIn(text, booked[0])
			self.assertEqual(len(mails), 2, [subject for subject, _ in mails])
		self.assertEqual(self.open(entry).location, f"{SUCCESS}?eid={attempt.name}&value=80.00")
		self.assertEqual(len(self.stripe.created), 1)
		self._assert_meta(attempt.name, entry)

	def _assert_meta(self, eid, entry):
		self.assertEqual(len(self.meta.sent), 1)
		url, form = self.meta.sent[0]
		self.assertNotIn("local-meta-fixture", url)
		self.assertNotIn("test_event_code", form)
		event = json.loads(form["data"])[0]
		self.assertEqual((event["event_name"], event["event_id"], event["action_source"]), ("Purchase", eid, "website"))
		self.assertLess(abs(event["event_time"] - time.time()), 60)
		self.assertEqual(event["custom_data"], {"value": 80.0, "currency": "AUD"})
		self.assertEqual(event["event_source_url"], "https://example.com/start/book/kids/")
		user = event["user_data"]
		self.assertEqual(user["em"], [hashlib.sha256(base._email(entry).encode()).hexdigest()])
		self.assertEqual(user["ph"], [hashlib.sha256(b"61400000000").hexdigest()])
		self.assertEqual((user["fbc"], user["client_user_agent"]), (FBC, "Fixture Browser"))
		self.assertNotIn("@", form["data"])

	def test_form_five_is_unchanged_and_other_forms_are_rejected(self):
		entry, payload = self.payload()
		payload["__submission"]["form_id"] = 5
		response = send(SITE, DIRECT, payload, DIRECT_SECRET)
		name = response.json["message"]["inquiry"]
		self.work()
		with self.site():
			doc = self.inquiry(name)
			self.assertEqual((doc.status, doc.course_session, doc.payment_pending), ("Booked", SESSION, 0))
			self.assertFalse(doc.pay_key_hash or doc.meta_fbc or doc.requested_course_session)
			self.assertEqual(self.attendance(name), 1)
			self.assertTrue(doc.trial_invoice)
			mails = self.emails(entry)
			self.assertEqual(len(mails), 2, [subject for subject, _ in mails])
			booked = next(body for subject, body in mails if subject.startswith("Trial Class Booked"))
			self.assertNotIn("parking", booked)
			self.assertNotIn("48 hours", booked)
		self.assertIn("booking request", self.open(form="5", sid=entry, pay_key=KEY).text)
		_, payload = self.payload()
		payload["__submission"]["form_id"] = 78
		self.assertEqual(send(SITE, DIRECT, payload, DIRECT_SECRET).status_code, 417)

	def test_simultaneous_clicks_issue_one_invoice(self):
		entry, name = self.submit()
		replies = []
		threads = [Thread(target=lambda: replies.append(self.open(entry).location)) for _ in range(4)]
		[thread.start() for thread in threads]
		[thread.join() for thread in threads]
		self.assertEqual(len(replies), 4)
		self.assertEqual(len(set(replies)), 1, replies)
		self.assertEqual(len(self.stripe.created), 1)
		with self.site():
			self.assertEqual(frappe.db.count("Sales Invoice", {"source_document": name}), 1)

	def test_repeated_delivery_keeps_one_inquiry(self):
		entry, payload = self.payload()
		names = {send(SITE, DIRECT, payload, DIRECT_SECRET).json["message"]["inquiry"] for _ in range(2)}
		self.assertEqual(len(names), 1)

	# --- paid, but the class needs staff -----------------------------------

	def test_full_class_is_charged_then_staff_choose_a_class(self):
		from qas_custom.services.inquiry import assign_inquiry_course_session_core

		entry, name = self.submit()
		session = self.checkout(entry)
		with self.site():
			frappe.db.set_value("Classroom", ROOM, "capacity", 1)
		self.addCleanup(self._reset_capacity)
		self._occupy()
		self.pay(session)
		with self.site():
			doc = self.inquiry(name)
			self.assertEqual((doc.status, doc.course_session, doc.payment_pending), ("Needs Review", None, 0))
			self.assertIn("已付款，待确认时间", doc.review_reason)
			self.assertIn("full", doc.review_reason)
			self.assertEqual(self.attendance(name), 0)
			subjects = [subject for subject, _ in self.emails(entry)]
			self.assertEqual(sum("received your payment" in subject for subject in subjects), 1, subjects)
			self.assertFalse(any("Booked" in subject for subject in subjects))
			assign_inquiry_course_session_core(name, SESSION)
		self.work()
		with self.site():
			doc = self.inquiry(name)
			self.assertEqual((doc.status, self.attendance(name)), ("Booked", 1))
			self.assertEqual(frappe.db.count("Sales Invoice", {"source_document": name}), 1)
			self.assertEqual(sum(subject.startswith("Trial Class Booked") for subject, _ in self.emails(entry)), 1)

	def _occupy(self):
		self.submit_form_five()

	def submit_form_five(self):
		_, payload = self.payload()
		payload["__submission"]["form_id"] = 5
		self.assertEqual(send(SITE, DIRECT, payload, DIRECT_SECRET).status_code, 200)

	def _reset_capacity(self):
		with self.site():
			frappe.db.set_value("Classroom", ROOM, "capacity", 500)

	def test_class_scheduled_after_submission_is_booked_on_payment(self):
		later = TRIAL_DATE + timedelta(days=7 * (2 + self.entry % 50 + int(time.time()) % 500))
		entry, name = self.submit(trialclassdate=later.isoformat())
		with self.site():
			doc = self.inquiry(name)
			self.assertEqual((doc.status, doc.requested_course_session), ("Awaiting Payment", None))
		session = self.checkout(entry)
		with self.site():
			created = f"fixture-later-{entry}"
			frappe.get_doc(doctype="Course Sessions", name=created, weekly_timeslot=TIMESLOT, session_date=later,
				status="Scheduled", start_time="10:00", end_time="11:00").db_insert()
		self.pay(session)
		with self.site():
			self.assertEqual((self.inquiry(name).status, self.inquiry(name).course_session), ("Booked", created))

	def test_wrong_weekday_is_still_charged(self):
		entry, name = self.submit(trialclassdate=(TRIAL_DATE + timedelta(days=1)).isoformat())
		self.pay(self.checkout(entry))
		with self.site():
			doc = self.inquiry(name)
			self.assertEqual((doc.status, doc.payment_pending), ("Needs Review", 0))
			self.assertIn("weekday", doc.review_reason)

	# --- never charged ------------------------------------------------------

	def test_requests_that_must_not_be_charged(self):
		cases = {"formname": f"{CAMPUS} - Unknown Course", "trialclassdate": "2020-03-30"}
		for field, value in cases.items():
			with self.subTest(field=field):
				entry, name = self.submit(**{field: value})
				self.assertIn("booking request", self.open(entry).text)
				with self.site():
					doc = self.inquiry(name)
					self.assertEqual((doc.status, doc.payment_pending, bool(doc.trial_invoice)), ("Needs Review", 0, False))
					self.assertIn("Online payment was not offered", doc.review_reason)

	def test_returning_from_stripe_resumes_with_a_cookie_of_this_site(self):
		entry, name = self.submit()
		opened = self.open(entry)
		self.assertEqual((opened.headers["Referrer-Policy"], opened.headers["Cache-Control"]), ("no-referrer", "no-store"))
		cookie = next(value for value in opened.headers.getlist("Set-Cookie") if value.startswith("qas_trial_resume="))
		for flag in ("Secure", "HttpOnly", "SameSite=Lax", "Path=" + ENTRY, "Max-Age=86400"):
			self.assertIn(flag, cookie)
		value = cookie.split(";")[0]
		self.assertNotIn(KEY, value)
		self.assertEqual(self.resume(value).location, opened.location)
		for other in ("", value[:-1] + ("0" if value[-1] != "0" else "1")):
			page = self.resume(other)
			self.assertEqual(page.status_code, 200)
			self.assertIn("We’ve received your booking request.", page.text)
			self.assertIn('<meta name="referrer" content="no-referrer">', page.text)
			self.assertFalse(any(row.startswith("qas_trial_resume=") for row in page.headers.getlist("Set-Cookie")))

	def resume(self, cookie):
		headers = {"X-Frappe-Site-Name": SITE, "Cookie": cookie}
		return Client(frappe_app(), Response, use_cookies=False).get(ENTRY, query_string={"resume": 1}, headers=headers)

	def test_website_key_stops_working_after_two_hours_but_links_do_not(self):
		entry, name = self.submit()
		with self.site():
			self.age(name, 119)
		self.checkout(entry)
		with self.site():
			self.age(name, 121)
			token = parse_qs(urlsplit(trial_checkout.link_url(name)).query)["t"][0]
		page = self.open(entry)
		self.assertEqual(page.status_code, 200)
		self.assertIn("We’ve received your booking request.", page.text)
		self.assertEqual(self.open(t=token).status_code, 303)

	def submit_again(self, entry, **changes):
		return self.submit(
			email=base._email(entry), student_name={"first_name": "Test", "last_name": f"Student {entry}"}, **changes
		)

	def test_paying_one_of_two_open_pages_closes_the_other(self):
		entry, first = self.submit()
		again, second = self.submit_again(entry)
		_, other_family = self.submit()
		first_page, second_page, other_page = self.checkout(entry), self.checkout(again), self.checkout(_)
		self.pay(second_page)
		self.assertEqual(self.stripe.sessions[first_page]["status"], "expired")
		self.assertEqual(self.stripe.sessions[other_page]["status"], "open")
		self.assertIn("booking request", self.open(entry).text)
		with self.site():
			self.assertEqual([self.inquiry(name).status for name in (first, second, other_family)],
				["Awaiting Payment", "Booked", "Awaiting Payment"])

	def test_repeated_submission_gets_one_reminder(self):
		entry, first = self.submit()
		again, second = self.submit_again(entry)
		with self.site():
			self.age(first, 40)
			self.age(second, 35)
			trial_checkout.run_payment_reminders()
			trial_checkout.run_payment_reminders()
			self.assertEqual(len(self.emails(entry)), 1)
			self.assertTrue(frappe.db.exists("Email Queue", {"reference_name": second}))
			self.assertFalse(frappe.db.exists("Email Queue", {"reference_name": first}))

	def test_no_reminder_after_paying_for_a_different_request(self):
		entry, first = self.submit()
		again, second = self.submit_again(entry, trialclassdate=(TRIAL_DATE + timedelta(days=1)).isoformat())
		self.pay(self.checkout(again))
		with self.site():
			self.assertTrue(self.inquiry(second).payment_completed_at)
			self.age(first)
			self.assertFalse(trial_checkout.send_payment_reminder(first)["sent"])

	def test_second_submission_of_a_paid_class_is_not_charged(self):
		entry, first = self.submit()
		again, payload = self.payload(email=base._email(entry), student_name={"first_name": "Test", "last_name": f"Student {entry}"})
		second = send(SITE, DIRECT, payload, DIRECT_SECRET).json["message"]["inquiry"]
		self.pay(self.checkout(entry))
		self.assertIn("booking request", self.open(again).text)
		with self.site():
			self.assertEqual(self.inquiry(first).student, self.inquiry(second).student)
			self.assertEqual((self.inquiry(second).status, self.inquiry(second).trial_invoice), ("Awaiting Payment", None))

	# --- failures -----------------------------------------------------------

	def test_meta_failure_never_affects_payment_and_is_retried(self):
		self.meta.status = 400
		entry, name = self.submit()
		self.pay(self.checkout(entry))
		with self.site():
			self.assertEqual(self.inquiry(name).status, "Booked")
			event = frappe.get_doc("Meta Conversion Event", {"inquiry": name})
			self.assertEqual((event.status, event.attempt_count), ("Pending", 1))
			self.assertIn("code 190", event.last_error)
			self.assertNotIn("local-meta-fixture", event.last_error)
			frappe.db.set_value("Meta Conversion Event", event.name, "next_retry_at", add_to_date(now_datetime(), minutes=-1))
		self.meta.status = 200
		with self.site():
			meta_conversions.retry_pending()
			self.assertEqual(frappe.db.get_value("Meta Conversion Event", event.name, "status"), "Sent")
			with patch.object(meta_conversions.trial_forms, "settings", side_effect=RuntimeError("fixture")):
				self.assertIsNone(meta_conversions.capture_stripe_payment(frappe.get_doc("QAS Stripe Payment", event.name)))

	def test_invoice_cancelled_before_payment_is_left_for_review(self):
		from qas_custom.services.school_admin import cancel_school_admin_invoice_data

		entry, name = self.submit()
		session = self.checkout(entry)
		with self.site():
			invoice = self.inquiry(name).trial_invoice
			cancel_school_admin_invoice_data(invoice, "fixture", send_notifications=False)
		self.pay(session)
		with self.site():
			self.assertEqual(frappe.db.get_value("QAS Stripe Payment", {"invoice": invoice}, "status"), "Needs Review")
			self.assertEqual(self.inquiry(name).status, "Awaiting Payment")
			self.age(name)
			self.assertFalse(trial_checkout.send_payment_reminder(name)["sent"])
		self.assertIn("booking request", self.open(entry).text)
		self.assertEqual(self.meta.sent, [])

	def test_booking_failure_still_records_payment_for_staff(self):
		entry, name = self.submit()
		session = self.checkout(entry)
		with patch.object(trial_checkout, "_place_for", side_effect=RuntimeError("fixture")):
			self.pay(session)
		with self.site():
			self.assertEqual((self.inquiry(name).status, self.inquiry(name).payment_pending), ("Needs Review", 0))

	def test_lost_job_is_recovered(self):
		entry, name = self.submit()
		session = self.checkout(entry)
		self.stripe.pay(session)
		self.assertEqual(self.stripe_webhook(session).status_code, 200)
		with self.site():
			get_queue("short").empty()
			self.assertEqual(self.inquiry(name).status, "Awaiting Payment")
			trial_checkout.recover_paid_inquiries()
			self.assertEqual(self.inquiry(name).status, "Booked")

	# --- staff actions ------------------------------------------------------

	def test_not_proceeding_cancels_quietly_and_stops_the_link(self):
		from qas_custom.services.school_admin import mark_school_admin_inquiry_inactive_data

		entry, name = self.submit()
		session = self.checkout(entry)
		with self.site():
			url = trial_checkout.payment_link(name)["url"]
			mark_school_admin_inquiry_inactive_data(name, "没有付款")
			doc = self.inquiry(name)
			self.assertEqual((doc.status, doc.inactive_reason), ("Inactive", "没有付款"))
			self.assertEqual(frappe.db.get_value("Sales Invoice", doc.trial_invoice, "docstatus"), 2)
		self.work()
		self.assertEqual(self.stripe.expired, [session])
		self.assertIn("booking request", self.open(t=parse_qs(urlsplit(url).query)["t"][0]).text)
		with self.site():
			self.assertEqual(self.emails(entry), [])

	def test_paid_in_stripe_cannot_be_marked_not_proceeding(self):
		from qas_custom.services.school_admin import mark_school_admin_inquiry_inactive_data

		entry, name = self.submit()
		self.stripe.pay(self.checkout(entry))
		with self.site(), self.assertRaises(frappe.ValidationError):
			mark_school_admin_inquiry_inactive_data(name, "没有付款")
		with self.site():
			self.assertEqual(self.inquiry(name).status, "Awaiting Payment")
			with self.assertRaises(frappe.ValidationError):
				trial_checkout.prepare_manual_payment(name)

	def test_cash_payment_books_without_meta_event(self):
		from qas_custom.services.school_admin import mark_school_admin_invoice_paid_data

		entry, name = self.submit()
		with self.site():
			prepared = trial_checkout.prepare_manual_payment(name)
			self.assertEqual(prepared["amount"], 80)
			mark_school_admin_invoice_paid_data(prepared["invoice"], {"mode_of_payment": "Cash"})
		self.work()
		with self.site():
			self.assertEqual((self.inquiry(name).status, self.attendance(name)), ("Booked", 1))
			self.assertFalse(frappe.db.exists("Meta Conversion Event", {"inquiry": name}))
		self.assertEqual(self.open(entry).location, SUCCESS)

	def test_staff_can_book_before_payment(self):
		from qas_custom.services.inquiry import assign_inquiry_course_session_core

		entry, name = self.submit()
		with self.site():
			assign_inquiry_course_session_core(name, SESSION)
			self.assertEqual((self.inquiry(name).status, self.attendance(name)), ("Booked", 1))
		self.pay(self.checkout(entry))
		with self.site():
			doc = self.inquiry(name)
			self.assertEqual((doc.status, doc.payment_pending, self.attendance(name)), ("Booked", 0, 1))

	def test_store_credit_covering_the_price_skips_stripe(self):
		from qas_custom.modules.billing import store_credit

		entry, name = self.submit()
		real = store_credit.get_invoice_payable_amount
		with patch.object(trial_checkout, "get_invoice_payable_amount", side_effect=lambda *a, **k: min(0, real(*a, **k))):
			self.assertEqual(self.open(entry).location, SUCCESS)
		self.assertEqual(self.stripe.created, [])
		with self.site():
			self.assertEqual(self.inquiry(name).status, "Booked")

	def test_payment_link_email_and_api_permissions(self):
		from qas_custom.api.school_admin import school_admin_get_trial_payment_link

		entry, name = self.submit()
		with self.site():
			detail = trial_checkout.email_payment_link(name, actor="Administrator")
			self.assertEqual(detail["inquiry"]["status"], "Awaiting Payment")
			self.assertEqual(detail["inquiry"]["waiting_minutes"], 0)
			with self.assertRaises(frappe.ValidationError):
				notification_commands.send_trial_class_reminder(name)
			self.assertEqual(len(self.emails(entry)), 1)
		with self.site(user="Guest"), self.assertRaises(frappe.PermissionError):
			school_admin_get_trial_payment_link(name)

	def test_settings_protect_form_five_and_require_complete_routes(self):
		with self.site():
			for route in (
				{"form_id": "5", "success_url": SUCCESS, "cancel_url": CANCEL},
				{"form_id": "abc", "success_url": SUCCESS, "cancel_url": CANCEL},
				{"form_id": "78", "enabled": 1, "success_url": SUCCESS},
				{"form_id": "78", "enabled": 1, "success_url": "http://example.com", "cancel_url": CANCEL},
				{"form_id": FORM, "enabled": 1, "success_url": SUCCESS, "cancel_url": CANCEL},
			):
				settings = frappe.get_single("QAS Trial Form Settings")
				settings.append("routes", route)
				with self.assertRaises(frappe.ValidationError):
					settings.save()

	def test_switching_the_route_off_stops_everything_except_payments_already_open(self):
		entry, name = self.submit()
		with self.site():
			url = trial_checkout.payment_link(name)["url"]
		session = self.checkout(entry)
		self._route(0)
		self.addCleanup(self._route, 1)
		_, payload = self.payload()
		self.assertEqual(send(SITE, DIRECT, payload, DIRECT_SECRET).status_code, 417)
		self.assertIn("booking request", self.open(t=parse_qs(urlsplit(url).query)["t"][0]).text)
		self.pay(session)
		with self.site():
			self.assertEqual(self.inquiry(name).status, "Booked")

	def _route(self, enabled):
		with self.site():
			settings = frappe.get_single("QAS Trial Form Settings")
			settings.routes[0].enabled = enabled
			settings.save()

	# --- reminder, overdue emails, report -----------------------------------

	def age(self, name, minutes=35):
		frappe.db.set_value("QAS Trial Form Settings", None, "reminder_enabled_at", add_to_date(now_datetime(), hours=-2))
		frappe.db.set_value("Inquiry", name, "creation", add_to_date(now_datetime(), minutes=-minutes), update_modified=False)
		frappe.db.commit()

	def test_one_reminder_only(self):
		entry, name = self.submit()
		with self.site():
			self.age(name, 20)
			trial_checkout.run_payment_reminders()
			self.assertEqual(self.emails(entry), [])
			self.age(name)
			trial_checkout.run_payment_reminders()
			trial_checkout.run_payment_reminders()
			mails = self.emails(entry)
			self.assertEqual([subject for subject, _ in mails], ["Finish booking your first class at Queensland Art School"])
			for text in (
				"Hi Test,", f"You started booking {COURSE} on Monday 30 March at 10:00 am at our {CAMPUS} studio, "
				"but the payment wasn’t completed, so the place isn’t held yet.", "Complete your booking",
				"Questions? Call 0422 688 077 or reply to this email.",
			):
				self.assertIn(text, mails[0][1])
			link = mails[0][1].split('href="')[1].split('"')[0]
		self.assertEqual(self.open(t=parse_qs(urlsplit(link).query)["t"][0]).status_code, 303)

	def test_no_reminder_when_paid_at_stripe_or_submitted_before_switch(self):
		entry, name = self.submit()
		self.stripe.pay(self.checkout(entry))
		older_entry, older = self.submit()
		with self.site():
			self.age(older)
			self.age(name)
			frappe.db.set_value("QAS Trial Form Settings", None, "reminder_enabled_at", add_to_date(now_datetime(), minutes=-34.5))
			trial_checkout.run_payment_reminders()
			self.assertFalse(trial_checkout.send_payment_reminder(name)["sent"])
			self.assertEqual(self.emails(entry) + self.emails(older_entry), [])

	def test_unpaid_booking_gets_no_overdue_email(self):
		from qas_custom.modules.notifications import invoice_overdue_reminders as overdue

		entry, name = self.submit()
		self.checkout(entry)
		with self.site():
			invoice = self.inquiry(name).trial_invoice
			frappe.db.set_value("Sales Invoice", invoice, "due_date", "2026-01-01")
			today = overdue._brisbane_date(None)
			self.assertNotIn(invoice, [row.name for row in overdue._get_overdue_invoice_candidates(today)])
			self.assertIn("awaiting", overdue._invoice_ineligible_reason(frappe.get_doc("Sales Invoice", invoice), today))
			frappe.db.set_value("Inquiry", name, "course_session", SESSION)
			self.assertIn(invoice, [row.name for row in overdue._get_overdue_invoice_candidates(today)])
			frappe.db.set_value("Inquiry", name, "course_session", None)

	def test_report_counts_a_booking_only_after_payment(self):
		def totals():
			rows = run_report("QAS Stats 6 Channels", ignore_prepared_report=True)["result"]
			return [sum(list(row.values())[index] for row in rows if row["channel"] == "Meta Ads") for index in (3, 6, 7, 8)]

		with self.site():
			before = totals()
		entry, name = self.submit()
		with self.site():
			self.assertEqual([b - a for a, b in zip(before, totals())], [0, 1, 1, 0])
			self.age(name)
		self.pay(self.checkout(entry))
		with self.site():
			self.assertEqual([b - a for a, b in zip(before, totals())], [1, 1, 0, 1])


def blank_pdf():
	from pypdf import PdfWriter

	output, writer = BytesIO(), PdfWriter()
	writer.add_blank_page(width=100, height=100)
	writer.write(output)
	return output.getvalue()


def frappe_app():
	from frappe.app import application

	return application
