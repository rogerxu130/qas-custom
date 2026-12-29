import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import frappe

from qas_custom.services import meta_conversions, trial_checkout, trial_forms


class TestTrialCheckout(TestCase):
	def test_link_token_round_trip_expiry_and_tampering(self):
		with patch.object(trial_checkout, "_signature", side_effect=lambda text: f"sig-{len(text)}-{text[-6:]}"):
			token = trial_checkout.sign_link_token("INQ-1")
			self.assertEqual(trial_checkout.read_link_token(token), "INQ-1")
			self.assertIsNone(trial_checkout.read_link_token(trial_checkout.sign_link_token("INQ-1", int(time.time()) - 1)))
			other = trial_checkout.sign_link_token("INQ-22")
			for bad in (None, "", "x", "a.b.c", token + "x", "é.é", other.split(".")[0] + "." + token.split(".")[1]):
				self.assertIsNone(trial_checkout.read_link_token(bad), bad)

	def test_pay_key_must_be_long_and_exact(self):
		stored = trial_forms.pay_key_hash("a" * 16)
		self.assertTrue(trial_forms.pay_key_matches("a" * 16, stored))
		for bad in ("a" * 15, "a" * 17, "", None, ["a" * 16], "a" * 201):
			self.assertFalse(trial_forms.pay_key_matches(bad, stored))
		self.assertFalse(trial_forms.pay_key_matches("", ""))

	def test_click_id_falls_back_to_the_landing_page_value(self):
		fields = trial_forms.pay_first_fields({"fbclid": "Abc_-1", "fbp": "<script>"})
		self.assertRegex(fields["meta_fbc"], r"^fb\.1\.\d{13}\.Abc_-1$")
		self.assertEqual(fields["meta_fbp"], "")

	def test_entry_ignores_unknown_forms_and_malformed_ids_without_waiting(self):
		with patch.object(trial_forms, "pay_first_route", return_value=None):
			self.assertEqual(trial_checkout.find_entry("5", "1", "k" * 32), (None, False))
		with patch.object(trial_forms, "pay_first_route", return_value=SimpleNamespace()):
			for sid, key in (("1 or 1", "k" * 32), ("", "k" * 32), ("1", "short")):
				self.assertEqual(trial_checkout.find_entry("77", sid, key), (None, False))

	def test_missing_settings_leave_every_form_on_the_original_flow(self):
		with patch.object(frappe, "db", SimpleNamespace(exists=lambda *args: False)):
			self.assertIsNone(trial_forms.pay_first_route("77"))

	def test_phone_is_sent_with_country_code(self):
		for phone in ("0400 000 000", "+61 400 000 000", "61400000000", "+61 (0)400 000 000", "0061400000000", "400000000"):
			self.assertEqual(meta_conversions.normalise_phone(phone), "61400000000", phone)
		self.assertEqual(meta_conversions.normalise_phone("+64 21 000 000"), "6421000000")
		self.assertEqual(meta_conversions.normalise_phone(None), "")
