from contextlib import ExitStack
from datetime import date
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from qas_custom.modules.workshop import invoicing
from qas_custom.modules.workshop.invoicing import format_session_dates, invoice_workshop_enrollments
from qas_custom.services.workshops import create_school_admin_workshop_invoice_data


INVOICING = "qas_custom.modules.workshop.invoicing"
WORKSHOPS = "qas_custom.services.workshops"


def _raise(message, *args, **kwargs):
	raise frappe.ValidationError(message)


class _TranslationPatched(TestCase):
	def setUp(self):
		for target in (INVOICING + "._", WORKSHOPS + "._"):
			patcher = patch(target, side_effect=lambda text: text)
			patcher.start()
			self.addCleanup(patcher.stop)
		patcher = patch(INVOICING + ".frappe", SimpleNamespace(throw=_raise))
		patcher.start()
		self.addCleanup(patcher.stop)


class _Meta:
	def has_field(self, _fieldname):
		return True


class _Invoice(frappe._dict):
	meta = _Meta()

	def __init__(self, **values):
		values.setdefault("items", [])
		values.setdefault("taxes", [])
		values.setdefault("grand_total", 0)
		super().__init__(payment_schedule=[], **values)
		self.insert = Mock()
		self.save = Mock()
		self.submit = Mock()
		self.run_method = Mock()

	def set(self, fieldname, value):
		self[fieldname] = value

	def append(self, fieldname, values):
		row = _Row(values)
		self[fieldname].append(row)
		return row


class _Row(frappe._dict):
	meta = _Meta()

	def set(self, fieldname, value):
		self[fieldname] = value


def _enrollment(name, offering="WSO-1", price=200):
	row = frappe._dict(
		name=name, status="Active", parent="PAR-1", student="STU-1", workshop_offering=offering,
		standard_price_snapshot=price, enrollment_date="2026-12-15", invoice=None,
	)
	row.save = Mock()
	return row


PRICING = {
	"items": [],
	"adjustments": [
		{"description": "Full week discount", "amount": -200, "source": {"type": "bundle", "bundle": "WBD-1", "bundle_title": "Week"}},
	],
	"lines": [],
	"applied_bundles": ["WBD-1"],
	"subtotal": 400,
	"discount_total": -200,
	"total": 200,
}
LINES = [
	{"key": "WEN-1", "offering": "WSO-1", "title": "Anime Bag", "label": "Mon 11 Jan 2027"},
	{"key": "WEN-2", "offering": "WSO-2", "title": "Clay Charms", "label": "Tue 12 Jan 2027"},
]


class TestWorkshopInvoicing(_TranslationPatched):
	def _run(self, *, existing=None, pricing=PRICING):
		new_invoice = _Invoice(name="SINV-NEW")
		frappe_stub = SimpleNamespace(
			db=SimpleNamespace(commit=Mock()),
			get_all=Mock(return_value=[frappe._dict(name="WSO-1", campus="UMG"), frappe._dict(name="WSO-2", campus="UMG")]),
			get_doc=Mock(return_value=existing),
			throw=_raise,
		)
		enrollments = [_enrollment("WEN-1"), _enrollment("WEN-2", "WSO-2")]
		with ExitStack() as stack:
			stack.enter_context(patch(INVOICING + ".frappe", frappe_stub))
			stack.enter_context(patch(INVOICING + ".get_invoice_customer", return_value="CUS-1"))
			stack.enter_context(patch(WORKSHOPS + "._workshop_invoice_item", return_value="Workshop Fee"))
			stack.enter_context(patch(WORKSHOPS + "._find_draft_workshop_invoice", return_value=existing.name if existing else None))
			stack.enter_context(patch(INVOICING + ".price_enrollments", return_value=(pricing, LINES, {})))
			factory = stack.enter_context(patch(INVOICING + ".new_invoice_draft", return_value=new_invoice))
			stack.enter_context(patch(INVOICING + ".disable_sales_invoice_auto_notifications"))
			stack.enter_context(patch(INVOICING + ".get_student_parent_name", return_value="Lily Chen"))
			stack.enter_context(patch(INVOICING + ".get_student_display_code", return_value="LIL-01"))
			stack.enter_context(patch(INVOICING + ".has_field", return_value=True))
			stack.enter_context(patch(INVOICING + ".sync_invoice_student_summary"))
			stack.enter_context(patch(INVOICING + ".apply_invoice_payment_snapshot"))
			stack.enter_context(patch(INVOICING + ".run_invoice_mutation_as_administrator", side_effect=lambda cb: cb()))
			stack.enter_context(patch("qas_custom.services.school_admin._resolve_invoice_adjustment_account", return_value="Sales - QAS"))
			stack.enter_context(patch("qas_custom.services.school_admin._resolve_invoice_adjustment_cost_center", return_value="Main - QAS"))
			result = invoice_workshop_enrollments(enrollments, pricing_source="INQ-1")
		frappe_stub.db.commit.assert_not_called()
		return SimpleNamespace(result=result, invoice=result["invoice"], enrollments=enrollments, factory=factory)

	def test_new_draft_has_standard_items_and_editable_engine_adjustment(self):
		run = self._run()
		invoice = run.invoice

		run.factory.assert_called_once_with(customer="CUS-1", parent="PAR-1", invoice_type="Workshop")
		self.assertEqual(invoice.source_doctype, "Workshop Enrollment")
		self.assertEqual(invoice.source_document, "WEN-1")
		self.assertEqual([row.rate for row in invoice["items"]], [200, 200])
		self.assertEqual(invoice["items"][0].description, "Anime Bag\nLily Chen\nUMG\nMon 11 Jan 2027")
		self.assertEqual(invoice["items"][1].enrollment, "WEN-2")
		self.assertEqual(len(invoice["taxes"]), 1)
		tax = invoice["taxes"][0]
		self.assertEqual(tax.charge_type, "Actual")
		self.assertEqual(tax.tax_amount, -200)
		self.assertEqual(tax.account_head, "Sales - QAS")
		self.assertEqual(tax.qas_is_invoice_adjustment, 1)
		self.assertIn("Workshop pricing (INQ-1): Bundle WBD-1", invoice.billing_note)
		invoice.insert.assert_called_once_with(ignore_permissions=True)
		invoice.submit.assert_not_called()
		for enrollment in run.enrollments:
			self.assertEqual(enrollment.invoice, "SINV-NEW")
			self.assertEqual(enrollment.invoice_status, "Draft")

	def test_existing_draft_keeps_items_and_manual_adjustments(self):
		manual = _Row(charge_type="Actual", tax_amount=-15, description="Manual", qas_is_invoice_adjustment=1, account_head="Sales - QAS")
		old_item = _Row(item_code="Workshop Fee", rate=200, qas_line_type="Workshop", enrollment="WEN-0")
		existing = _Invoice(name="SINV-OLD", items=[old_item], taxes=[manual], billing_note="Earlier note")
		run = self._run(existing=existing)

		run.factory.assert_not_called()
		self.assertIs(existing["items"][0], old_item)
		self.assertEqual(len(existing["items"]), 3)
		self.assertIs(existing["taxes"][0], manual)
		self.assertEqual([row.tax_amount for row in existing["taxes"]], [-15, -200])
		self.assertTrue(existing.billing_note.startswith("Earlier note\n"))
		existing.save.assert_called_once_with(ignore_permissions=True)
		self.assertFalse(run.result["created"])

	def test_no_adjustment_rows_when_engine_finds_no_discount(self):
		run = self._run(pricing=dict(PRICING, adjustments=[]))

		self.assertEqual(run.invoice["taxes"], [])
		run.invoice.run_method.assert_not_called()

	def test_rejects_enrollment_that_is_not_active(self):
		enrollment = _enrollment("WEN-9")
		enrollment.status = "Planned"
		with self.assertRaises(frappe.ValidationError):
			invoice_workshop_enrollments([enrollment], pricing_source="x")

	def test_rejects_mixed_families(self):
		other = _enrollment("WEN-9")
		other.parent = "PAR-2"
		with self.assertRaises(frappe.ValidationError):
			invoice_workshop_enrollments([_enrollment("WEN-1"), other], pricing_source="x")


class TestDateLabel(TestCase):
	def test_formats_single_and_ranges(self):
		self.assertEqual(format_session_dates([date(2027, 1, 11)]), "Mon 11 Jan 2027")
		self.assertEqual(format_session_dates([date(2027, 1, 15), date(2027, 1, 11)]), "Mon 11 – Fri 15 Jan 2027")
		self.assertEqual(format_session_dates([date(2027, 1, 30), date(2027, 2, 2)]), "Sat 30 Jan – Tue 2 Feb 2027")
		self.assertEqual(format_session_dates([]), "")


class TestAdminWorkshopInvoiceEntry(_TranslationPatched):
	def _stub(self):
		return SimpleNamespace(
			db=SimpleNamespace(get_value=Mock(return_value=None), commit=Mock()),
			get_doc=Mock(),
			session=SimpleNamespace(user="admin@example.com"),
			throw=_raise,
		)

	def test_admin_click_invoices_the_student_batch_through_engine(self):
		enrollment = _enrollment("WEN-1")
		enrollment.reload = Mock()
		batch = [enrollment, _enrollment("WEN-2", "WSO-2")]
		stub = self._stub()
		with ExitStack() as stack:
			stack.enter_context(patch(WORKSHOPS + ".frappe", stub))
			stack.enter_context(patch(WORKSHOPS + "._require_school_admin"))
			stack.enter_context(patch(WORKSHOPS + "._required_doc", return_value=enrollment))
			stack.enter_context(patch(WORKSHOPS + ".get_invoice_customer", return_value="CUS-1"))
			stack.enter_context(patch(WORKSHOPS + "._find_draft_workshop_invoice", return_value=None))
			stack.enter_context(patch(WORKSHOPS + "._enrollment_payload", side_effect=lambda row: {"name": row.name}))
			stack.enter_context(patch(INVOICING + ".uninvoiced_active_enrollments_for_student", return_value=batch))
			engine = stack.enter_context(patch(INVOICING + ".invoice_workshop_enrollments", return_value={
				"invoice": SimpleNamespace(name="SINV-1"), "created": True, "pricing": {"discount_total": -60},
			}))
			result = create_school_admin_workshop_invoice_data("WEN-1")

		engine.assert_called_once()
		self.assertEqual(engine.call_args.args[0], batch)
		self.assertEqual(result["invoice"], "SINV-1")
		self.assertEqual(result["workshop_enrollments"], ["WEN-1", "WEN-2"])
		self.assertEqual(result["discount_total"], -60)
		self.assertFalse(result["reused"])
		stub.db.commit.assert_called_once_with()

	def test_existing_draft_line_only_relinks(self):
		enrollment = _enrollment("WEN-1")
		invoice = _Invoice(name="SINV-OLD", grand_total=170, items=[_Row(qas_line_type="Workshop", enrollment="WEN-1")])
		stub = self._stub()
		stub.get_doc = Mock(return_value=invoice)
		with ExitStack() as stack:
			stack.enter_context(patch(WORKSHOPS + ".frappe", stub))
			stack.enter_context(patch(WORKSHOPS + "._require_school_admin"))
			stack.enter_context(patch(WORKSHOPS + "._required_doc", return_value=enrollment))
			stack.enter_context(patch(WORKSHOPS + ".get_invoice_customer", return_value="CUS-1"))
			stack.enter_context(patch(WORKSHOPS + "._find_draft_workshop_invoice", return_value="SINV-OLD"))
			stack.enter_context(patch(WORKSHOPS + "._enrollment_payload", side_effect=lambda row: {"name": row.name}))
			engine = stack.enter_context(patch(INVOICING + ".invoice_workshop_enrollments"))
			result = create_school_admin_workshop_invoice_data("WEN-1")

		engine.assert_not_called()
		self.assertTrue(result["reused"])
		self.assertEqual(enrollment.invoice, "SINV-OLD")
		invoice.save.assert_not_called()

	def test_rejects_enrollment_already_invoiced(self):
		enrollment = _enrollment("WEN-1")
		enrollment.invoice = "SINV-OLD"
		with patch(WORKSHOPS + ".frappe", self._stub()), \
			patch(WORKSHOPS + "._require_school_admin"), \
			patch(WORKSHOPS + "._required_doc", return_value=enrollment):
			with self.assertRaises(frappe.ValidationError):
				create_school_admin_workshop_invoice_data("WEN-1")


class TestPricingInputs(TestCase):
	def test_bundles_load_only_active_records_containing_the_offerings(self):
		calls = []

		def get_all(doctype, **kwargs):
			calls.append((doctype, kwargs.get("filters")))
			if doctype == "Workshop Bundle Discount Offering" and kwargs.get("pluck") == "parent":
				return ["WBD-1", "WBD-2"]
			if doctype == "Workshop Bundle Discount":
				return [frappe._dict(name="WBD-1", title="Week", minimum_count=None, discount_type="Percentage",
					discount_value=20, combine_with_early_bird=0, invoice_description="Week")]
			return [frappe._dict(parent="WBD-1", workshop_offering="WSO-1"), frappe._dict(parent="WBD-1", workshop_offering="WSO-2")]

		with patch(INVOICING + ".frappe", SimpleNamespace(get_all=get_all)):
			bundles = invoicing.load_active_bundles(["WSO-1"])

		self.assertEqual(bundles[0]["offerings"], ["WSO-1", "WSO-2"])
		self.assertEqual(calls[1][1]["status"], "Active")
