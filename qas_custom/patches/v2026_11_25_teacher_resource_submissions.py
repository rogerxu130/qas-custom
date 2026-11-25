import frappe


def execute():
    frappe.reload_doc('qas_custom', 'doctype', 'teaching_resource')
    frappe.db.add_index('Teaching Resource', ['uploaded_by_teacher', 'status', 'submitted_at'])
