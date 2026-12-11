"""Workshop invoice pricing engine.

The only place that turns Workshop Enrollments into money. Website registration
and the School Admin "Create Draft Invoice" action both call it, so the same
enrollments always produce the same invoice.

``price_workshop_batch`` is pure: it receives plain dictionaries and never reads
or writes the database. Rules (early bird price/deadline, bundle discounts) are
data maintained in School Admin; nothing here names a specific Workshop.

Rules
-----
* Every invoice item uses the Enrollment's standard price snapshot.
* Every saving is a separate negative adjustment the admin can edit or delete.
* A bundle triggers when the batch contains at least ``minimum_count`` of its
  Offerings (blank = all of them). Its discount is calculated on the standard
  price total of the selected bundle Offerings, or on their early-bird-adjusted
  total when ``combine_with_early_bird`` is set.
* When Offerings fall into several triggered bundles, bundles are chosen
  greedily by the extra saving they give over plain early bird pricing, and an
  Offering is used by at most one bundle. A bundle that saves the parent no more
  than early bird pricing alone is not applied.
* Offerings outside an applied bundle get early bird pricing when the line's
  pricing date is on or before the Offering's early bird deadline.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal


def money(value) -> float:
	return float(Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _as_date(value):
	if value in (None, ""):
		return None
	if isinstance(value, datetime):
		return value.date()
	if isinstance(value, date):
		return value
	return date.fromisoformat(str(value)[:10])


def early_bird_saving(line) -> float:
	"""Saving for one line if its pricing date qualifies, else 0."""
	standard = money(line.get("standard_price"))
	early_price = money(line.get("early_bird_price"))
	deadline = _as_date(line.get("early_bird_deadline"))
	pricing_date = _as_date(line.get("pricing_date"))
	if early_price <= 0 or not deadline or not pricing_date:
		return 0.0
	if pricing_date > deadline or early_price >= standard:
		return 0.0
	return money(standard - early_price)


def _bundle_discount(bundle, base) -> float:
	value = Decimal(str(bundle.get("discount_value") or 0))
	if value <= 0 or base <= 0:
		return 0.0
	if bundle.get("discount_type") == "Percentage":
		return money(min(Decimal(str(base)), Decimal(str(base)) * value / Decimal(100)))
	return money(min(Decimal(str(base)), value))


def _evaluate_bundle(bundle, lines):
	members = set(bundle.get("offerings") or [])
	if not members:
		return None
	selected = [line for line in lines if line["offering"] in members]
	required = int(bundle.get("minimum_count") or 0) or len(members)
	if len({line["offering"] for line in selected}) < required:
		return None
	combine = bool(int(bundle.get("combine_with_early_bird") or 0))
	standard_total = money(sum(money(line["standard_price"]) for line in selected))
	early_total = money(sum(early_bird_saving(line) for line in selected))
	base = money(standard_total - early_total) if combine else standard_total
	discount = _bundle_discount(bundle, base)
	total_saving = money(discount + (early_total if combine else 0))
	return {
		"bundle": bundle,
		"lines": selected,
		"base": base,
		"discount": discount,
		"advantage": money(total_saving - early_total),
		"combine": combine,
	}


def price_workshop_batch(lines, bundles):
	"""Price one batch of Workshop Enrollments for one student.

	``lines``: dicts with ``key`` (Workshop Enrollment), ``offering``, ``title``,
	``label`` (parent-facing date text), ``standard_price``, ``early_bird_price``,
	``early_bird_deadline`` and ``pricing_date``.

	``bundles``: Active Workshop Bundle Discount dicts with ``name``, ``title``,
	``offerings`` (list of Offering names), ``minimum_count``, ``discount_type``,
	``discount_value``, ``combine_with_early_bird`` and ``invoice_description``.
	"""
	lines = [dict(line) for line in lines]
	candidates = [result for result in (_evaluate_bundle(b, lines) for b in bundles or []) if result]
	candidates.sort(key=lambda c: (-c["advantage"], str(c["bundle"].get("name") or "")))

	applied = []
	used = set()
	for candidate in candidates:
		if candidate["advantage"] <= 0 or candidate["discount"] <= 0:
			continue
		keys = {line["key"] for line in candidate["lines"]}
		if keys & used:
			continue
		used |= keys
		applied.append(candidate)

	bundle_by_key = {}
	for candidate in applied:
		for line in candidate["lines"]:
			bundle_by_key[line["key"]] = candidate

	items = []
	early_adjustments = []
	line_results = []
	for line in lines:
		standard = money(line["standard_price"])
		candidate = bundle_by_key.get(line["key"])
		saving = early_bird_saving(line)
		gets_early_bird = saving > 0 and (candidate is None or candidate["combine"])
		items.append({"key": line["key"], "offering": line["offering"], "rate": standard})
		if gets_early_bird:
			label = f" ({line['label']})" if line.get("label") else ""
			early_adjustments.append({
				"description": f"Early bird – {line.get('title') or line['offering']}{label}",
				"amount": -saving,
				"source": {"type": "early_bird", "offering": line["offering"], "workshop_enrollment": line["key"]},
			})
		line_results.append({
			"workshop_enrollment": line["key"],
			"offering": line["offering"],
			"standard_price": standard,
			"early_bird_saving": saving if gets_early_bird else 0.0,
			"bundle": candidate["bundle"].get("name") if candidate else None,
		})

	bundle_adjustments = []
	for candidate in applied:
		bundle = candidate["bundle"]
		bundle_adjustments.append({
			"description": bundle.get("invoice_description") or bundle.get("title") or "Bundle discount",
			"amount": -candidate["discount"],
			"source": {
				"type": "bundle",
				"bundle": bundle.get("name"),
				"bundle_title": bundle.get("title"),
				"offerings": [line["offering"] for line in candidate["lines"]],
				"base": candidate["base"],
			},
		})

	adjustments = early_adjustments + bundle_adjustments
	subtotal = money(sum(item["rate"] for item in items))
	discount_total = money(sum(adj["amount"] for adj in adjustments))
	return {
		"items": items,
		"adjustments": adjustments,
		"lines": line_results,
		"applied_bundles": [c["bundle"].get("name") for c in applied],
		"subtotal": subtotal,
		"discount_total": discount_total,
		"total": money(subtotal + discount_total),
	}
