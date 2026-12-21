from unittest import TestCase
from unittest.mock import Mock, patch

from qas_custom.modules.inquiry import attribution


class TestInquiryAttribution(TestCase):
	def test_channel_rules_and_precedence(self):
		cases = [
			({"gclid": "123", "utm_campaign": "gbp-post"}, "Google Ads"),
			({"gbraid": "123"}, "Google Ads"),
			({"wbraid": "123"}, "Google Ads"),
			({"utm_source": " Google ", "utm_medium": "PPC"}, "Google Ads"),
			({"utm_source": "Facebook", "utm_medium": "cpc"}, "Meta Ads"),
			({"utm_source": "ig", "utm_medium": "paid_social"}, "Meta Ads"),
			({"fbclid": "123", "utm_medium": "paid"}, "Meta Ads"),
			({"utm_source": "digital-news", "utm_medium": "cpc"}, "Other referral"),
			({"utm_campaign": "gbp-post"}, "Google Maps / GBP"),
			({"qas_referrer": "https://chatgpt.com/"}, "AI"),
			({"qas_referrer": "https://gemini.google.com/"}, "AI"),
			({"utm_source": "perplexity"}, "AI"),
			({"qas_referrer": "https://www.google.com/"}, "Organic search"),
			({"qas_referrer": "https://www.bing.com/"}, "Organic search"),
			({"fbclid": "123"}, "Social (organic)"),
			({"fbclid": "123", "qas_referrer": "https://google.com/"}, "Social (organic)"),
			({"qas_referrer": "https://www.instagram.com/"}, "Social (organic)"),
			({"utm_term": "art"}, "Other referral"),
			({"qas_referrer": "https://example.com/"}, "Other referral"),
		]
		for payload, channel in cases:
			with self.subTest(payload=payload):
				self.assertEqual(attribution.extract_attribution(payload)["channel"], channel)

	def test_missing_and_empty_attribution(self):
		self.assertIsNone(attribution.extract_attribution({"email": "test@example.com"}))
		empty = {key: "" for key in attribution.FIELD_MAP}
		self.assertEqual(
			attribution.extract_attribution(empty),
			{**dict.fromkeys(attribution.FIELD_MAP.values(), ""), "channel": "Direct / unknown"},
		)
		self.assertEqual(
			attribution.extract_attribution({"qas_landing": "https://example.com/"})["channel"],
			"Direct / unknown",
		)

	def test_value_sanitization(self):
		values = attribution.extract_attribution({
			"gclid": "a" * 201,
			"utm_content": '  quotes "here" 😀\n\r\x00  ',
			"utm_campaign": {"not": "a scalar"},
			"utm_medium": ["also not a scalar"],
			"utm_term": 42,
		})
		self.assertEqual(values["gclid"], "a" * 200)
		self.assertEqual(values["utm_content"], 'quotes "here" 😀')
		self.assertEqual(values["utm_campaign"], "")
		self.assertEqual(values["utm_medium"], "")
		self.assertEqual(values["utm_term"], "42")

	def test_raw_payload_copy(self):
		original = {"formname": "Trial", **dict.fromkeys(attribution.FIELD_MAP, "test")}
		self.assertEqual(attribution.without_attribution(original), {"formname": "Trial"})
		self.assertEqual(len(original), 12)

	def test_apply_checks_metadata_and_tolerates_errors(self):
		doc = Mock()
		doc.meta.has_field.side_effect = lambda field: field == "channel"
		values = {"channel": "Google Ads", "gclid": "123"}
		attribution.apply_attribution(doc, values)
		doc.update.assert_called_once_with({"channel": "Google Ads"})
		doc.meta.has_field.side_effect = ValueError
		with patch.object(attribution, "log_submission_error") as log:
			attribution.apply_attribution(doc, values)
			log.assert_called_once()
