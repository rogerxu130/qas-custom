from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe

from qas_custom.modules.billing import payment_vouchers as vouchers
from qas_custom.modules.billing import store_credit


class TestPaymentVouchers(TestCase):
	def setUp(self):
		self.invoice = frappe._dict(name="INV-1", docstatus=1, outstanding_amount=30, currency="AUD")
		self.voucher = frappe._dict(name="ABC", code="ABC", face_cents=2000, status="Available")
		self.db = Mock()
		self.db.get_value.return_value = None
		self.fake_frappe = SimpleNamespace(
			db=self.db,
			PermissionError=PermissionError,
			get_doc=Mock(return_value=self.invoice),
			session=SimpleNamespace(user="staff@example.test"),
			throw=Mock(side_effect=self._throw),
		)
		for patcher in (
			patch.object(vouchers, "frappe", self.fake_frappe),
			patch.object(vouchers, "_", side_effect=lambda message: message),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	@staticmethod
	def _throw(message, exception=ValueError):
		raise exception(message)

	def test_amounts_are_validated_and_capped_to_outstanding(self):
		for face, applied, remaining, forfeited in [(20, 20, 10, 0), (30, 30, 0, 0), (50, 30, 0, 20)]:
			self.voucher.face_cents = vouchers._face_cents(face)
			quote = vouchers._preview(self.invoice, True, self.voucher)
			self.assertEqual(
				(quote["applied_cents"], quote["remaining_cents"], quote["forfeited_cents"]),
				(applied * 100, remaining * 100, forfeited * 100),
			)
		for bad in ("0", "-1", "1.001", "NaN", "1e99999999", "invalid"):
			with self.subTest(bad=bad), self.assertRaises(ValueError):
				vouchers._face_cents(bad)

	def test_zero_balance_and_unavailable_vouchers_are_rejected(self):
		for status in ("Used", "Voided"):
			self.voucher.status = status
			with self.assertRaisesRegex(ValueError, status.lower()):
				vouchers._preview(self.invoice, True, self.voucher)
		self.voucher.status = "Available"
		self.invoice.outstanding_amount = 0
		with self.assertRaisesRegex(ValueError, "no outstanding"):
			vouchers._preview(self.invoice, True, self.voucher)

	def test_campus_role_requires_access_to_all_invoice_campuses(self):
		with (
			patch.object(vouchers, "_roles", return_value={"Campus Admin"}),
			patch.object(vouchers, "voucher_scope", return_value=(True, {"West", "North"})),
			patch("qas_custom.services.campus_admin._require_campus_admin_profile", return_value={"campuses": ["West"]}),
		):
			with self.assertRaises(PermissionError):
				vouchers._authorized_invoice(self.invoice.name, lock=True)
			with self.assertRaises(PermissionError):
				vouchers._require_school_admin()
		self.fake_frappe.get_doc.assert_called_once_with("Sales Invoice", self.invoice.name)

	def test_enrollment_campus_counts_even_on_a_line_without_course_type(self):
		self.invoice['items'] = [
			frappe._dict(qas_line_type="Course Fee", enrollment="ENR-W"),
			frappe._dict(qas_line_type="Other", enrollment="ENR-N"),
		]
		self.db.get_value.side_effect = ["TIME-W", "West", "TIME-N", "North"]
		self.assertEqual(vouchers._course_campuses(self.invoice), {"West", "North"})

	def test_changed_balance_returns_new_quote_before_posting(self):
		with (
			patch.object(vouchers, "payment_mutations_enabled", return_value=True),
			patch.object(vouchers, "_authorized_invoice", return_value=(self.invoice, True, {"West"})) as authorize,
			patch.object(vouchers, "_get_voucher", return_value=self.voucher),
			patch.object(vouchers, "_post_funding") as fund,
		):
			changed = vouchers.redeem(self.invoice.name, self.voucher.code, 3500, uuid4())
		self.assertTrue(changed["changed"])
		self.assertEqual(changed["preview"]["outstanding_cents"], 3000)
		authorize.assert_called_once_with(self.invoice.name, lock=True)
		fund.assert_not_called()

	def test_repeat_confirmation_returns_saved_result(self):
		key = str(uuid4())
		self.voucher.update({
			"request_key": key, "status": "Used", "invoice": self.invoice.name,
			"redeemed_by": self.fake_frappe.session.user, "outstanding_cents": 3000,
		})
		with (
			patch.object(vouchers, "payment_mutations_enabled", return_value=True),
			patch.object(vouchers, "_authorized_invoice", return_value=(self.invoice, True, {"West"})),
			patch.object(vouchers, "_get_voucher", return_value=self.voucher),
			patch.object(vouchers, "_result", return_value={"applied_cents": 2000}) as result,
			patch.object(vouchers, "_post_funding") as fund,
		):
			self.assertEqual(vouchers.redeem(self.invoice.name, "ABC", 3000, key), {"applied_cents": 2000})
			with self.assertRaisesRegex(ValueError, "different request"):
				vouchers.redeem(self.invoice.name, "ABC", 2500, key)
		result.assert_called_once_with(self.invoice.name, self.voucher)
		fund.assert_not_called()

	def test_live_balance_blocks_a_stale_cash_allocation(self):
		self.db.get_value.return_value = frappe._dict(
			docstatus=1, currency="AUD", is_return=False, outstanding_amount=10,
		)
		entry = frappe._dict(
			references=[frappe._dict(reference_doctype="Sales Invoice", reference_name="INV-1", allocated_amount=15)],
			flags=frappe._dict(),
		)
		with self.assertRaisesRegex(ValueError, "changed"):
			vouchers.lock_payment_invoice_references(entry, "before_submit")
		self.assertTrue(self.db.get_value.call_args.kwargs["for_update"])

	def test_stale_erpnext_outstanding_after_posting_aborts_instead_of_overwriting_balance(self):
		self.db.get_value.return_value = 25
		entry = frappe._dict(flags=frappe._dict(voucher_expected_outstanding={"INV-1": 5}))
		with self.assertRaisesRegex(ValueError, "Retry"):
			vouchers.verify_invoice_allocations(entry)

	def test_earmarked_entries_are_excluded_from_spendable_credit(self):
		db = Mock()
		db.get_value.side_effect = [25, 8]
		with patch.object(store_credit, "_ledger_available", return_value=True), patch.object(
			store_credit, "frappe", SimpleNamespace(db=db),
		):
			self.assertEqual(store_credit.get_store_credit_balance(customer="CUST"), 17)
		for query in db.get_value.call_args_list:
			self.assertEqual(query.args[1]["transaction_type"], ["not in", store_credit.VOUCHER_LEDGER_TYPES])
