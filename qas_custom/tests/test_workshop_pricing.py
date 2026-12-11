from unittest import TestCase

from qas_custom.modules.workshop.pricing import early_bird_saving, price_workshop_batch


DAYS = {
	"WSO-2026-00009": ("Anime Ita Bag & Badges", "Mon 11 Jan 2027"),
	"WSO-2026-00010": ("Clay Charms & Pet Keychains", "Tue 12 Jan 2027"),
	"WSO-2026-00011": ("Anime Capsule Toy Art", "Wed 13 Jan 2027"),
	"WSO-2026-00012": ("Anime Cushion Design", "Thu 14 Jan 2027"),
	"WSO-2026-00013": ("Acrylic Anime Art Disc", "Fri 15 Jan 2027"),
}
OIL = "WSO-2026-00014"

FULL_WEEK = {
	"name": "WBD-2026-00001",
	"title": "Jan 2027 Holiday Camp – all 5 days",
	"offerings": list(DAYS),
	"minimum_count": None,
	"discount_type": "Percentage",
	"discount_value": 20,
	"combine_with_early_bird": 0,
	"invoice_description": "Full week discount – 20% off all 5 workshops",
}


def day(offering, pricing_date="2026-12-15"):
	title, label = DAYS[offering]
	return {
		"key": f"WEN-{offering[-2:]}",
		"offering": offering,
		"title": title,
		"label": label,
		"standard_price": 200,
		"early_bird_price": 170,
		"early_bird_deadline": "2027-01-01",
		"pricing_date": pricing_date,
	}


def oil(pricing_date="2026-12-15"):
	return {
		"key": "WEN-OIL",
		"offering": OIL,
		"title": "5-Day Oil Painting Program",
		"label": "Mon 11 – Fri 15 Jan 2027",
		"standard_price": 800,
		"early_bird_price": 0,
		"early_bird_deadline": None,
		"pricing_date": pricing_date,
	}


class TestWorkshopPricing(TestCase):
	def test_two_single_days_in_december_get_early_bird(self):
		result = price_workshop_batch([day("WSO-2026-00009"), day("WSO-2026-00010")], [FULL_WEEK])

		self.assertEqual([item["rate"] for item in result["items"]], [200, 200])
		self.assertEqual([adj["amount"] for adj in result["adjustments"]], [-30, -30])
		self.assertEqual(
			result["adjustments"][0]["description"],
			"Early bird – Anime Ita Bag & Badges (Mon 11 Jan 2027)",
		)
		self.assertEqual(result["subtotal"], 400)
		self.assertEqual(result["total"], 340)
		self.assertEqual(result["applied_bundles"], [])

	def test_deadline_day_is_inclusive_and_next_day_is_not(self):
		self.assertEqual(early_bird_saving(day("WSO-2026-00009", "2027-01-01")), 30)
		self.assertEqual(early_bird_saving(day("WSO-2026-00009", "2027-01-02")), 0)

	def test_two_single_days_on_2_january_pay_standard_price(self):
		lines = [day("WSO-2026-00009", "2027-01-02"), day("WSO-2026-00010", "2027-01-02")]
		result = price_workshop_batch(lines, [FULL_WEEK])

		self.assertEqual(result["adjustments"], [])
		self.assertEqual(result["total"], 400)

	def test_all_five_days_use_bundle_instead_of_early_bird(self):
		result = price_workshop_batch([day(name) for name in DAYS], [FULL_WEEK])

		self.assertEqual(result["subtotal"], 1000)
		self.assertEqual(len(result["adjustments"]), 1)
		adjustment = result["adjustments"][0]
		self.assertEqual(adjustment["amount"], -200)
		self.assertEqual(adjustment["description"], "Full week discount – 20% off all 5 workshops")
		self.assertEqual(adjustment["source"]["bundle"], "WBD-2026-00001")
		self.assertEqual(result["total"], 800)
		self.assertEqual(result["applied_bundles"], ["WBD-2026-00001"])
		self.assertTrue(all(line["bundle"] == "WBD-2026-00001" for line in result["lines"]))

	def test_four_days_do_not_trigger_full_week_and_get_early_bird(self):
		result = price_workshop_batch([day(name) for name in list(DAYS)[:4]], [FULL_WEEK])

		self.assertEqual(result["total"], 680)
		self.assertEqual(len(result["adjustments"]), 4)
		self.assertEqual(result["applied_bundles"], [])

	def test_oil_painting_has_no_early_bird(self):
		result = price_workshop_batch([oil()], [FULL_WEEK])

		self.assertEqual(result["adjustments"], [])
		self.assertEqual(result["total"], 800)

	def test_new_offering_and_bundle_are_priced_from_data_alone(self):
		lines = [
			{"key": "A", "offering": "WSO-X1", "title": "Pottery", "standard_price": 150, "pricing_date": "2027-03-01"},
			{"key": "B", "offering": "WSO-X2", "title": "Weaving", "standard_price": 150, "pricing_date": "2027-03-01"},
			{"key": "C", "offering": "WSO-X3", "title": "Print", "standard_price": 100, "pricing_date": "2027-03-01"},
		]
		bundle = {
			"name": "WBD-X", "title": "Any two", "offerings": ["WSO-X1", "WSO-X2", "WSO-X3"],
			"minimum_count": 2, "discount_type": "Fixed Amount", "discount_value": 50,
			"combine_with_early_bird": 0, "invoice_description": "Pick two – $50 off",
		}
		result = price_workshop_batch(lines, [bundle])

		self.assertEqual(result["subtotal"], 400)
		self.assertEqual(result["adjustments"][0]["amount"], -50)
		self.assertEqual(result["total"], 350)

	def test_changed_bundle_percentage_changes_new_prices(self):
		thirty = dict(FULL_WEEK, discount_value=30)
		result = price_workshop_batch([day(name) for name in DAYS], [thirty])

		self.assertEqual(result["total"], 700)

	def test_combine_with_early_bird_discounts_the_early_bird_total(self):
		combined = dict(FULL_WEEK, combine_with_early_bird=1)
		result = price_workshop_batch([day(name) for name in DAYS], [combined])

		amounts = [adj["amount"] for adj in result["adjustments"]]
		self.assertEqual(amounts, [-30, -30, -30, -30, -30, -170])
		self.assertEqual(result["total"], 680)

	def test_bundle_worse_than_early_bird_is_not_applied(self):
		small = dict(FULL_WEEK, discount_value=10)
		result = price_workshop_batch([day(name) for name in DAYS], [small])

		self.assertEqual(result["applied_bundles"], [])
		self.assertEqual(result["total"], 850)

	def test_bundle_still_applies_after_early_bird_expires(self):
		small = dict(FULL_WEEK, discount_value=10)
		result = price_workshop_batch([day(name, "2027-01-05") for name in DAYS], [small])

		self.assertEqual(result["applied_bundles"], ["WBD-2026-00001"])
		self.assertEqual(result["total"], 900)

	def test_overlapping_bundles_use_the_better_one_only(self):
		weekdays_three = {
			"name": "WBD-A", "title": "Mon-Wed", "offerings": list(DAYS)[:3], "minimum_count": None,
			"discount_type": "Fixed Amount", "discount_value": 60, "combine_with_early_bird": 0,
			"invoice_description": "Mon–Wed pack",
		}
		result = price_workshop_batch([day(name, "2027-01-05") for name in DAYS], [weekdays_three, FULL_WEEK])

		self.assertEqual(result["applied_bundles"], ["WBD-2026-00001"])
		self.assertEqual(result["total"], 800)

	def test_non_overlapping_bundles_can_both_apply(self):
		first = {
			"name": "WBD-A", "title": "Mon+Tue", "offerings": list(DAYS)[:2], "minimum_count": None,
			"discount_type": "Fixed Amount", "discount_value": 40, "combine_with_early_bird": 0,
			"invoice_description": "Mon+Tue",
		}
		second = dict(first, name="WBD-B", title="Wed+Thu", offerings=list(DAYS)[2:4], invoice_description="Wed+Thu")
		lines = [day(name, "2027-01-05") for name in list(DAYS)[:4]]
		result = price_workshop_batch(lines, [first, second])

		self.assertEqual(sorted(result["applied_bundles"]), ["WBD-A", "WBD-B"])
		self.assertEqual(result["total"], 720)

	def test_percentage_discount_rounds_to_cents(self):
		lines = [
			{"key": "A", "offering": "O1", "standard_price": 33.33, "pricing_date": "2027-01-05"},
			{"key": "B", "offering": "O2", "standard_price": 33.33, "pricing_date": "2027-01-05"},
		]
		bundle = {"name": "B", "offerings": ["O1", "O2"], "discount_type": "Percentage", "discount_value": 15,
			"invoice_description": "15%"}
		result = price_workshop_batch(lines, [bundle])

		self.assertEqual(result["adjustments"][0]["amount"], -10.0)
		self.assertEqual(result["total"], 56.66)

	def test_fixed_bundle_never_exceeds_base(self):
		lines = [
			{"key": "A", "offering": "O1", "standard_price": 20, "pricing_date": "2027-01-05"},
			{"key": "B", "offering": "O2", "standard_price": 20, "pricing_date": "2027-01-05"},
		]
		bundle = {"name": "B", "offerings": ["O1", "O2"], "discount_type": "Fixed Amount", "discount_value": 100,
			"invoice_description": "Big"}
		self.assertEqual(price_workshop_batch(lines, [bundle])["total"], 0)

	def test_early_bird_price_not_below_standard_is_ignored(self):
		line = dict(day("WSO-2026-00009"), standard_price=150)
		self.assertEqual(early_bird_saving(line), 0)
