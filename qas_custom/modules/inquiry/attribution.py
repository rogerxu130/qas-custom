"""Normalize marketing attribution for trial inquiries."""

import re
from contextlib import suppress
from unicodedata import category

import frappe

FIELD_MAP = {
	"gclid": "gclid",
	"gbraid": "gbraid",
	"wbraid": "wbraid",
	"fbclid": "fbclid",
	"utm_source": "utm_source",
	"utm_medium": "utm_medium",
	"utm_campaign": "utm_campaign",
	"utm_term": "utm_term",
	"utm_content": "utm_content",
	"qas_landing": "landing_page",
	"qas_referrer": "first_referrer",
}
UNKNOWN_BEFORE = "Unknown (before tracking)"
PAID_GOOGLE = {"cpc", "ppc", "paid"}
PAID_META = {"cpc", "paid", "paid_social", "paidsocial"}


def _clean_value(value):
	if type(value) not in (str, int, float):
		return ""
	return "".join(char for char in str(value) if category(char) != "Cc").strip()[:200]


def extract_attribution(payload, submission_id=None):
	try:
		if not any(key in payload for key in FIELD_MAP):
			return None
		values = {field: _clean_value(payload.get(key)) for key, field in FIELD_MAP.items()}
		values["channel"] = classify_channel(values)
		return values
	except Exception:
		log_submission_error("Trial attribution extraction failed", submission_id)
		return None


def classify_channel(values):
	def get(key):
		return re.sub(r"\s+", "", str(values.get(key) or "")).lower()

	source, medium, campaign, referrer = (
		get("utm_source"), get("utm_medium"), get("utm_campaign"), get("first_referrer")
	)
	google_click = any(get(key) for key in ("gclid", "gbraid", "wbraid"))
	fbclid = bool(get("fbclid"))
	tokens = set(re.split(r"[^a-z0-9]+", source))
	meta = any(name in source for name in ("facebook", "instagram")) or bool(tokens & {"meta", "fb", "ig"})

	if google_click or ("google" in source and medium in PAID_GOOGLE):
		return "Google Ads"
	if (meta or fbclid) and medium in PAID_META:
		return "Meta Ads"
	if campaign.startswith("gbp-"):
		return "Google Maps / GBP"
	if any(name in text for text in (source, referrer)
	       for name in ("chatgpt", "openai", "perplexity", "gemini", "copilot", "claude")):
		return "AI"
	if not fbclid and any(name in referrer for name in ("google.", "bing.", "duckduckgo.", "yahoo.")):
		return "Organic search"
	if fbclid or any(name in referrer for name in ("facebook", "instagram")):
		return "Social (organic)"
	if source or referrer or any(get(key) for key in ("utm_medium", "utm_campaign", "utm_term", "utm_content")):
		return "Other referral"
	return "Direct / unknown"


def without_attribution(payload):
	return {key: value for key, value in payload.items() if key not in FIELD_MAP}


def apply_attribution(doc, values):
	if not values:
		return
	try:
		doc.update({field: value for field, value in values.items() if doc.meta.has_field(field)})
	except Exception:
		log_submission_error("Trial attribution could not be applied", doc.get("external_submission_id"))


def enrich_if_missing(inquiry, values):
	"""Lock the existing row so simultaneous deliveries cannot overwrite its source."""
	fields = ["channel", *FIELD_MAP.values()]
	if not values or not all(frappe.get_meta("Inquiry").has_field(field) for field in fields):
		return False
	current = frappe.db.get_value(
		"Inquiry", inquiry, ["inquiry_type", *fields], as_dict=True, for_update=True
	)
	if not current or current.inquiry_type != "Trial Lesson" or any(current[field] for field in fields):
		return False
	frappe.db.set_value("Inquiry", inquiry, values, update_modified=False)
	return True


def log_submission_error(title, submission_id, exception_type=None):
	# Only include IDs in the recognized form submission format.
	match = re.fullmatch(r"(?:fluent_form:[0-9]+:)?[0-9]{1,20}", str(submission_id or ""))
	message = f"Submission: {match[0] if match else '(unavailable)'}"
	if exception_type:
		message += f"\nException: {exception_type}"
	with suppress(Exception):
		frappe.log_error(title=title, message=message, defer_insert=True)
