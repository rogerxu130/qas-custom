from datetime import date
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe

from qas_custom.modules.billing import payment_vouchers as vouchers
from qas_custom.modules.billing import store_credit


class FakeDuplicateError(Exception):
	pass


class TestPaymentVouchers(TestCase):
	def setUp(self):
		self.invoice = frappe._dict(name="INV-1", docstatus=1, outstanding_amount=30, currency="AUD")
		self.voucher = frappe._dict(
			name="A2B3C4D5", code="A2B3C4D5", face_cents=2000, status="Available",
			expiry_date="2026-12-31", note="RedNote Promo",
		)
		self.db = Mock()
		self.db.get_value.return_value = None
		self.db.exists.return_value = False
		self.fake_frappe = SimpleNamespace(
			db=self.db,
			PermissionError=PermissionError,
			DuplicateEntryError=FakeDuplicateError,
			DoesNotExistError=KeyError,
			get_doc=Mock(return_value=self.invoice),
			get_all=Mock(return_value=[]),
			session=SimpleNamespace(user="staff@example.test"),
			throw=Mock(side_effect=self._throw),
		)
		for patcher in (
			patch.object(vouchers, "frappe", self.fake_frappe),
			patch.object(vouchers, "_", side_effect=lambda message: message),
			patch.object(vouchers, "_brisbane_today", return_value=date(2026, 11, 27)),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	@staticmethod
	def _throw(message, exception=ValueError):
		raise exception(message)

	def test_generated_codes_are_8_char_mixed_unambiguous_and_retry_collisions(self):
		for _ in range(50):
			code = vouchers._generate_code()
			self.assertEqual(len(code), 8)
			self.assertTrue(all(ch in vouchers.CODE_ALPHABET for ch in code))
			self.assertFalse(any(ch in "0O1I" for ch in code))
			self.assertTrue(any(ch in vouchers.CODE_DIGITS for ch in code))
			self.assertTrue(any(ch in vouchers.CODE_LETTERS for ch in code))

		created_docs = []

		def make_doc(data):
			doc = frappe._dict(data)
			if len(created_docs) == 0:
				doc.insert = Mock(side_effect=FakeDuplicateError("duplicate"))
			else:
				doc.insert = Mock()
			doc.as_dict = lambda: dict(doc)
			created_docs.append(doc)
			return doc

		self.db.exists.side_effect = [True, False, False]
		self.fake_frappe.get_doc.side_effect = make_doc
		with patch.object(vouchers, "_roles", return_value={"School Admin"}):
			issued = vouchers.issue("68", expiry_date="2026-12-31", note="  小红书双十一   活动 ")
		self.assertEqual(len(created_docs), 2)
		self.assertEqual(len(issued["code"]), 8)
		self.assertEqual(issued["face_cents"], 6800)
		self.assertEqual(issued["expiry_date"], "2026-12-31")
		self.assertEqual(issued["note"], "小红书双十一 活动")

	def test_code_validation_rejects_ambiguous_chars_and_keeps_legacy_hex_support(self):
		self.assertTrue(vouchers._valid_code("A2B3C4D5"))
		self.assertTrue(vouchers._valid_code("0123456789ABCDEF0123"))
		for invalid in ("A0B3C4D5", "AOB3C4D5", "A1B3C4D5", "AIB3C4D5", "ABC123", "A2B3C4D5E"):
			with self.subTest(invalid=invalid):
				self.assertFalse(vouchers._valid_code(invalid))

	def test_expiry_date_is_required_not_past_and_enforced_at_redemption(self):
		with patch.object(vouchers, "_roles", return_value={"School Admin"}):
			with self.assertRaisesRegex(ValueError, "Select an expiry date"):
				vouchers.issue("50", expiry_date="")
			with self.assertRaisesRegex(ValueError, "today or later"):
				vouchers.issue("50", expiry_date="2026-11-26")

		# Valid on the expiry date itself in Brisbane time
		self.voucher.expiry_date = "2026-11-27"
		quote = vouchers._preview(self.invoice, True, self.voucher)
		self.assertEqual(quote["applied_cents"], 2000)

		# Expired the day after expiry_date
		self.voucher.expiry_date = "2026-11-26"
		with self.assertRaisesRegex(ValueError, "expired on 2026-11-26"):
			vouchers._preview(self.invoice, True, self.voucher)

	def test_only_one_voucher_allowed_per_invoice(self):
		self.db.exists.return_value = True
		self.fake_frappe.get_all.return_value = [
			frappe._dict(code="A2B3C4D5", applied_cents=1000, redeemed_at="2026-11-27", reversed_at=None),
		]
		with patch.object(vouchers, "voucher_scope", return_value=(True, {"West"})):
			fields = vouchers.invoice_fields(self.invoice)
		self.assertFalse(fields["can_apply_voucher"])

		self.db.get_value.return_value = "A2B3C4D5"
		with self.assertRaisesRegex(ValueError, "Only one payment voucher"):
			vouchers._preview(self.invoice, True, self.voucher, locked=True)

	def test_history_supports_query_search_and_marks_expired_items(self):
		self.db.sql.return_value = [
			frappe._dict(code="A2B3C4D5", face_cents=6800, status="Available", expiry_date=date(2026, 11, 20), note="Promo A"),
			frappe._dict(code="K7M8N9P2", face_cents=5000, status="Available", expiry_date=date(2026, 12, 0o1), note="Promo B"),
		]
		with patch.object(vouchers, "_roles", return_value={"School Admin"}):
			res = vouchers.history(query="Promo", status="Expired")
		sql_text, sql_params = self.db.sql.call_args.args[:2]
		self.assertIn("`expiry_date` < %(today)s", sql_text)
		self.assertIn("COALESCE(`note`, '') LIKE %(like)s", sql_text)
		self.assertEqual(sql_params["like"], "%Promo%")
		self.assertEqual(res["items"][0]["status"], "Expired")
		self.assertEqual(res["items"][1]["status"], "Available")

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
			self.assertEqual(vouchers.redeem(self.invoice.name, "A2B3C4D5", 3000, key), {"applied_cents": 2000})
			with self.assertRaisesRegex(ValueError, "different request"):
				vouchers.redeem(self.invoice.name, "A2B3C4D5", 2500, key)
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

	def test_earmarked_entries_are_excluded_from_spendable_credit_and_summary(self):
		db = Mock()
		db.get_value.side_effect = [25, 8, 25, 8]
		db.has_column.return_value = True
		get_all = Mock(return_value=[])
		fake = SimpleNamespace(db=db, get_all=get_all)
		with (
			patch.object(store_credit, "_ledger_available", return_value=True),
			patch.object(store_credit, "resolve_parent_customer", return_value=("PAR-1", "CUST")),
			patch.object(store_credit, "frappe", fake),
		):
			self.assertEqual(store_credit.get_store_credit_balance(customer="CUST"), 17)
			summary = store_credit.get_store_credit_summary(customer="CUST")
		self.assertEqual(summary["balance"], 17)
		self.assertEqual(
			get_all.call_args.kwargs["filters"]["transaction_type"],
			["not in", store_credit.VOUCHER_LEDGER_TYPES],
		)

	def test_cancelled_invoice_subtracts_voucher_reversal_from_applied_store_credit(self):
		db = Mock()
		db.get_value.side_effect = [30, 30]
		db.get_values.side_effect = [[20, 15], [15]]
		with (
			patch.object(store_credit, "_ledger_available", return_value=True),
			patch.object(store_credit, "_invoice_store_credit_journal_amount", return_value=999),
			patch.object(store_credit, "frappe", SimpleNamespace(db=db)),
		):
			self.assertEqual(store_credit.get_invoice_store_credit_applied("INV-1"), 0.0)
			self.assertEqual(store_credit.get_invoice_store_credit_applied("INV-1", locked=True), 20.0)

