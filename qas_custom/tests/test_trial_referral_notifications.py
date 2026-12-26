import re
from html import unescape
from unittest import TestCase
from unittest.mock import MagicMock, patch

from qas_custom.modules.notifications import trial_referral_notifications as notifications
from qas_custom.modules.notifications.trial_referral_notifications import _referral_message, _referral_subject


class TestTrialReferralNotifications(TestCase):
	def setUp(self):
		for target, replacement in (
			("frappe.format_value", lambda value, *args, **kwargs: "$ {0:,.2f}".format(value)),
			("_", lambda message: message),
		):
			patcher = patch(
				"qas_custom.modules.notifications.trial_referral_notifications." + target,
				side_effect=replacement,
			)
			patcher.start()
			self.addCleanup(patcher.stop)

	def referral_context(self, event_kind, **overrides):
		return {
			"event_kind": event_kind,
			"school_name": "Queensland Art School",
			"recipient": {"first_name": "Grace"},
			"amount": 30,
			"referred_parent_name": "Mia Chen",
			"referred_student_name": "Ava Chen",
			"portal_url": "https://portal.queenslandartschool.com/credit",
			**overrides,
		}

	def paragraphs(self, message):
		return [unescape(text) for text in re.findall(r'white-space:pre-line;">(.*?)</p>', message, re.S)]

	def test_trial_discount_email_copy_is_unchanged(self):
		context = self.referral_context("trial_discount")
		message = _referral_message(context)

		self.assertEqual(_referral_subject(context), "Your referral has received a trial class discount")
		self.assertIn(">Thank you for your referral</h1>", message)
		self.assertEqual(
			self.paragraphs(message),
			[
				"Hi Grace,",
				"Thank you for helping another family discover Queensland Art School.",
				"Because of your referral, Mia Chen's child, Ava Chen has received a $ 30.00 discount on their trial class.",
				"If Ava Chen enrols in a full-term class, we will add $ 30.00 Store Credit to your account as a thank-you.",
				"Kind regards,\nQueensland Art School",
			],
		)

	def test_conversion_reward_email_copy(self):
		context = self.referral_context("conversion_reward")
		message = _referral_message(context)

		self.assertEqual(
			_referral_subject(context), "$30 credit added to your account. Thank you for your referral"
		)
		self.assertIn(">Your referral reward is ready</h1>", message)
		self.assertIn('href="https://portal.queenslandartschool.com/credit"', message)
		self.assertIn(">View Parent Portal</a>", message)
		self.assertEqual(
			self.paragraphs(message),
			[
				"Hi Grace,",
				"Good news: Mia Chen's child Ava Chen has enrolled in a full-term class at Queensland Art School.",
				"As a thank-you, we have added $30 Store Credit to your account. "
				"It will be applied automatically to your next term invoice.",
				"There is no limit on referrals. If another family you know books a trial and gives your name, "
				"the same applies again.",
				"Kind regards,\nQueensland Art School",
			],
		)

	def test_conversion_reward_amount_keeps_cents_and_thousands(self):
		for amount, label in ((30, "$30"), (32.5, "$32.50"), (100, "$100"), (1000, "$1,000")):
			context = self.referral_context("conversion_reward", amount=amount)
			self.assertTrue(_referral_subject(context).startswith(label + " credit added"))
			self.assertIn("added {0} Store Credit".format(label), _referral_message(context))

	def test_conversion_reward_missing_names_use_fallbacks(self):
		for parent, student, expected in (
			("", "Ava Chen", "Good news: the referred parent's child Ava Chen has enrolled"),
			("Mia Chen", "", "Good news: Mia Chen's child their child has enrolled"),
			("", "", "Good news: the student you referred has enrolled"),
			(None, None, "Good news: the student you referred has enrolled"),
		):
			for first_name in ("", None):
				message = _referral_message(
					self.referral_context(
						"conversion_reward",
						recipient={"first_name": first_name},
						referred_parent_name=parent,
						referred_student_name=student,
					)
				)
				paragraphs = self.paragraphs(message)
				self.assertEqual(paragraphs[0], "Hi,")
				self.assertEqual(
					paragraphs[1], expected + " in a full-term class at Queensland Art School."
				)
				self.assertNotIn("None", message)

	def test_conversion_reward_escapes_names(self):
		message = _referral_message(
			self.referral_context(
				"conversion_reward",
				recipient={"first_name": "<b>Grace</b>"},
				referred_parent_name="<i>Mia</i>",
				referred_student_name="<script>Ava</script>",
			)
		)
		for raw in ("<b>", "<i>", "<script>"):
			self.assertNotIn(raw, message)
		self.assertIn("&lt;script&gt;Ava&lt;/script&gt;", message)

	def test_conversion_reward_uses_ledger_amount(self):
		class Inquiry(dict):
			name = "INQ-1"

		with patch.multiple(
			notifications,
			verified_referral_parent=lambda doc: "PAR-1",
			_parent_recipient=lambda parent: {"email": "", "for_user": None, "first_name": ""},
			get_invoice_settings=lambda: {},
			referral_conversion_reward_amount=lambda: 30,
			_referral_reward=lambda inquiry: {"name": "LEDGER-1", "credit_amount": 45},
			_parent_portal_url=lambda path: path,
		), patch.object(notifications.frappe, "get_doc", return_value=Inquiry(status="Converted")):
			context = notifications._build_referral_context("conversion_reward", "INQ-1")

		self.assertEqual(
			_referral_subject(context), "$45 credit added to your account. Thank you for your referral"
		)

	def test_repeat_trigger_is_not_queued_again(self):
		db = MagicMock()
		db.exists.return_value = True
		with patch.object(notifications.frappe, "db", db), patch.object(
			notifications, "_notification_event_exists", return_value=True
		), patch.object(notifications.frappe, "enqueue") as enqueue:
			result = notifications.queue_referral_conversion_reward_notification("INQ-1")

		self.assertTrue(result["duplicate"])
		enqueue.assert_not_called()
