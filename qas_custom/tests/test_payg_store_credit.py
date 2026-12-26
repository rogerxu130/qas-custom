from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from qas_custom.modules.billing import store_credit


class Invoice(frappe._dict):
	def add_comment(self, *args):
		pass


def payg_invoice(line_type="PAYG Card", **values):
	return Invoice(
		doctype="Sales Invoice",
		name="SINV-PAYG",
		customer="CUS-1",
		parent="PAR-1",
		docstatus=1,
		grand_total=400,
		outstanding_amount=400,
		qas_invoice_type="PAYG Card",
		items=[frappe._dict(qas_line_type=line_type)],
		**values,
	)


class TestPaygStoreCredit(TestCase):
	def test_purchase_and_exchange_invoices_accept_store_credit(self):
		for line_type in ("PAYG Card", "PAYG Exchange"):
			self.assertEqual(
				store_credit._store_credit_application_eligibility(payg_invoice(line_type)), (True, None)
			)

	def test_shop_and_other_invoices_still_do_not(self):
		for values in ({"qas_invoice_type": "Store Order"}, {"qas_invoice_type": "Other"}):
			self.assertFalse(store_credit._store_credit_application_eligibility(frappe._dict(items=[], **values))[0])

	def test_bonus_and_voucher_course_rule_is_unchanged(self):
		self.assertFalse(store_credit._is_course_invoice(payg_invoice()))

	def submit(self, balance):
		invoice = payg_invoice()
		entry = frappe._dict(name="LEDGER-1", balance_after=0)
		with patch.object(store_credit.frappe, "get_doc", return_value=invoice), patch.object(
			store_credit.frappe, "db", MagicMock()
		), patch.multiple(
			store_credit,
			_=lambda text: text,
			resolve_parent_customer=lambda **kwargs: ("PAR-1", "CUS-1"),
			get_store_credit_balance=lambda **kwargs: balance,
			_invoice_store_credit_applied=lambda *args, **kwargs: 0,
			ensure_store_credit_journal_entry=lambda *args, **kwargs: "JE-1",
			sync_invoice_store_credit_snapshot=lambda *args, **kwargs: None,
		), patch.object(store_credit, "create_store_credit_entry", return_value=entry) as create:
			store_credit.apply_store_credit_on_sales_invoice_submit(invoice)
		return create

	def test_submit_applies_available_balance_up_to_invoice_total(self):
		for balance, applied in ((30, 30), (1000, 400)):
			create = self.submit(balance)
			create.assert_called_once()
			self.assertEqual(create.call_args.kwargs["debit_amount"], applied)
			self.assertEqual(create.call_args.kwargs["invoice"], "SINV-PAYG")

	def test_submit_without_balance_applies_nothing(self):
		self.submit(0).assert_not_called()
