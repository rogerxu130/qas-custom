import frappe


@frappe.whitelist(allow_guest=True, methods=["POST"])
def website_registration_create(payload=None):
	"""Website Workshop registration webhook. Server-to-server only; see
	docs/workshop/website-workshop-registration-api.md in the qas-parent-portal repository."""
	from qas_custom.services.workshop_website_registration import create_registration

	return create_registration(payload)
