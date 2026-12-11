from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from qas_custom.services import school_admin


def _invoice(**values):
	values.setdefault("items", [])
	return SimpleNamespace(name="INV", get=lambda key, default=None: values.get(key, default))


class TestWorkshopDraftInvoiceDeletion(TestCase):
	def run_clear(self, action="deleted", workshop_enrollments=("WEN-51", "WEN-52")):
		fake = SimpleNamespace(
			get_all=Mock(return_value=list(workshop_enrollments)),
			db=SimpleNamespace(set_value=Mock(), exists=Mock(return_value=False)),
		)
		with patch.object(school_admin, "frappe", fake), \
			patch.object(school_admin, "_", side_effect=lambda text: text), \
			patch.object(school_admin, "_doctype_available", return_value=True), \
			patch.object(school_admin, "_has_field", return_value=True), \
			patch.object(school_admin, "_add_comment") as audit:
			school_admin._clear_deleted_invoice_enrollment_snapshot(_invoice(
				source_doctype="Workshop Enrollment", source_document="WEN-51",
			), action=action)
		return fake, audit

	def test_delete_clears_every_workshop_enrollment_on_the_draft(self):
		fake, audit = self.run_clear()
		fake.get_all.assert_called_once_with(
			"Workshop Enrollment", filters={"invoice": "INV"}, pluck="name", limit_page_length=0,
		)
		for name in ("WEN-51", "WEN-52"):
			fake.db.set_value.assert_any_call(
				"Workshop Enrollment", name,
				{"invoice": None, "invoice_status": None, "invoice_amount": 0},
				update_modified=True,
			)
			audit.assert_any_call(
				"Workshop Enrollment", name,
				"Draft invoice INV was deleted by School Admin; workshop enrollment invoice link was cleared.",
			)
		self.assertEqual(fake.db.set_value.call_count, 2)

	def test_cancel_keeps_workshop_enrollment_links(self):
		fake, audit = self.run_clear(action="cancelled")
		fake.get_all.assert_not_called()
		fake.db.set_value.assert_not_called()
		audit.assert_not_called()

	def test_missing_workshop_doctype_skips_cleanup(self):
		fake = SimpleNamespace(get_all=Mock(), db=SimpleNamespace(set_value=Mock()))
		with patch.object(school_admin, "frappe", fake), \
			patch.object(school_admin, "_doctype_available", return_value=False):
			self.assertEqual(school_admin._clear_deleted_invoice_workshop_enrollment_links(_invoice()), [])
		fake.get_all.assert_not_called()
