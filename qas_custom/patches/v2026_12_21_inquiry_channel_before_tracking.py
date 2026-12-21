import frappe


def execute():
	frappe.db.sql(
		"""
		UPDATE `tabInquiry`
		SET channel = 'Unknown (before tracking)'
		WHERE COALESCE(channel, '') = ''
		"""
	)
