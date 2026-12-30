import frappe

from qas_custom.services.payment_collection_requests import (
	create_campus_payment_request_data,
	get_campus_payment_requests_data,
	search_campus_payment_targets_data,
)

from qas_custom.services.password_reset import (
	confirm_campus_admin_password_reset,
	request_campus_admin_password_reset,
	validate_campus_admin_password_reset_token,
)
from qas_custom.services.campus_admin import (
	get_campus_admin_trial_payment_link_data,
	prepare_campus_admin_trial_payment_data,
	send_campus_admin_trial_payment_link_data,
	add_campus_admin_inquiry_note_data,
	convert_campus_admin_inquiry_data,
	get_campus_admin_csrf_token_data,
	get_campus_admin_contacts_data,
	get_campus_admin_course_session_data,
	get_campus_admin_course_sessions_data,
	get_campus_admin_current_term_enrollments_data,
	get_campus_admin_linkable_enrollments_data,
	get_campus_admin_session_photo_content_data,
	get_campus_admin_session_video_content_data,
	get_campus_admin_conversion_sessions_data,
	get_campus_admin_dashboard_data,
	get_campus_admin_inquiries_data,
	get_campus_admin_inquiry_filter_options_data,
	get_campus_admin_inquiry_data,
	get_campus_admin_me_data,
	get_campus_admin_teacher_directory_data,
	mark_campus_admin_inquiry_cancelled_data,
	mark_campus_admin_inquiry_completed_data,
	mark_campus_admin_inquiry_follow_up_data,
	mark_campus_admin_inquiry_further_trial_booked_data,
	mark_campus_admin_inquiry_inactive_data,
	mark_campus_admin_inquiry_no_show_data,
	mark_campus_admin_trial_invoice_paid_data,
	reopen_campus_admin_inquiry_data,
	send_campus_admin_trial_class_reminder_data,
	link_campus_admin_inquiry_enrollment_data,
)


@frappe.whitelist(allow_guest=True)
def campus_admin_request_password_reset(email=None):
	return request_campus_admin_password_reset(email)


@frappe.whitelist(allow_guest=True)
def campus_admin_validate_password_reset_token(token=None):
	return validate_campus_admin_password_reset_token(token)


@frappe.whitelist(allow_guest=True)
def campus_admin_confirm_password_reset(token=None, new_password=None):
	return confirm_campus_admin_password_reset(token, new_password)


@frappe.whitelist()
def campus_admin_get_me():
	return get_campus_admin_me_data()


@frappe.whitelist()
def campus_admin_get_csrf_token():
	return get_campus_admin_csrf_token_data()


@frappe.whitelist()
def campus_admin_get_teacher_directory(query=None, limit=300):
	return get_campus_admin_teacher_directory_data(query=query, limit=limit)


@frappe.whitelist()
def campus_admin_search_payment_targets(query=None, campus=None, limit=40):
	return search_campus_payment_targets_data(query=query, campus=campus, limit=limit)


@frappe.whitelist()
def campus_admin_get_payment_requests(status=None, campus=None, query=None, limit=80):
	return get_campus_payment_requests_data(status=status, campus=campus, query=query, limit=limit)


@frappe.whitelist()
def campus_admin_create_payment_request(payload=None):
	return create_campus_payment_request_data(payload=payload)


@frappe.whitelist()
def campus_admin_mark_trial_invoice_paid(invoice=None, payload=None):
	return mark_campus_admin_trial_invoice_paid_data(invoice=invoice, payload=payload)


@frappe.whitelist()
def campus_admin_get_dashboard(from_date=None, to_date=None):
	return get_campus_admin_dashboard_data(from_date=from_date, to_date=to_date)


@frappe.whitelist()
def campus_admin_get_inquiries(
	status=None,
	inquiry_type=None,
	from_date=None,
	to_date=None,
	campus=None,
	queue=None,
	query=None,
	course=None,
	limit=None,
):
	return get_campus_admin_inquiries_data(
		status=status,
		inquiry_type=inquiry_type,
		from_date=from_date,
		to_date=to_date,
		campus=campus,
		queue=queue,
		query=query,
		course=course,
		limit=limit,
	)


@frappe.whitelist()
def campus_admin_get_inquiry_filter_options(campus=None):
	return get_campus_admin_inquiry_filter_options_data(campus=campus)


@frappe.whitelist()
def campus_admin_get_inquiry(inquiry=None):
	return get_campus_admin_inquiry_data(inquiry=inquiry)


@frappe.whitelist()
def campus_admin_get_contacts(from_date=None, to_date=None, campus=None, course_session=None, query=None):
	return get_campus_admin_contacts_data(
		from_date=from_date,
		to_date=to_date,
		campus=campus,
		course_session=course_session,
		query=query,
	)


@frappe.whitelist()
def campus_admin_get_current_term_enrollments(query=None, limit=50):
	return get_campus_admin_current_term_enrollments_data(query=query, limit=limit)


@frappe.whitelist()
def campus_admin_get_course_sessions(
	term=None,
	campus=None,
	course=None,
	from_date=None,
	to_date=None,
	include_inactive_terms=0,
	include_inactive_timeslots=0,
	limit=160,
):
	return get_campus_admin_course_sessions_data(
		term=term,
		campus=campus,
		course=course,
		from_date=from_date,
		to_date=to_date,
		include_inactive_terms=include_inactive_terms,
		include_inactive_timeslots=include_inactive_timeslots,
		limit=limit,
	)


@frappe.whitelist()
def campus_admin_get_course_session(course_session=None):
	return get_campus_admin_course_session_data(course_session=course_session)


@frappe.whitelist()
def campus_admin_get_course_session_photo(course_session=None, photo_post=None, photo_idx=None):
	payload = get_campus_admin_session_photo_content_data(
		course_session=course_session,
		photo_post=photo_post,
		photo_idx=photo_idx,
	)
	frappe.local.response.filename = payload["filename"]
	frappe.local.response.filecontent = payload["content"]
	frappe.local.response.content_type = payload["content_type"]
	frappe.local.response.display_content_as = "inline"
	frappe.local.response.type = "download"


@frappe.whitelist()
def campus_admin_get_course_session_video(course_session=None, video_post=None):
	payload = get_campus_admin_session_video_content_data(
		course_session=course_session,
		video_post=video_post,
	)
	frappe.local.response.filename = payload["filename"]
	frappe.local.response.filecontent = payload["content"]
	frappe.local.response.content_type = payload["content_type"]
	frappe.local.response.display_content_as = payload["display_content_as"]
	frappe.local.response.type = "download"


@frappe.whitelist()
def campus_admin_add_inquiry_note(inquiry=None, note=None):
	return add_campus_admin_inquiry_note_data(inquiry=inquiry, note=note)


@frappe.whitelist()
def campus_admin_send_trial_class_reminder(inquiry=None):
	return send_campus_admin_trial_class_reminder_data(inquiry=inquiry)


@frappe.whitelist(methods=["POST"])
def campus_admin_send_trial_payment_link(inquiry=None):
	return send_campus_admin_trial_payment_link_data(inquiry=inquiry)


@frappe.whitelist(methods=["GET"])
def campus_admin_get_trial_payment_link(inquiry=None):
	return get_campus_admin_trial_payment_link_data(inquiry=inquiry)


@frappe.whitelist(methods=["POST"])
def campus_admin_prepare_trial_payment(inquiry=None):
	return prepare_campus_admin_trial_payment_data(inquiry=inquiry)


@frappe.whitelist()
def campus_admin_mark_inquiry_completed(inquiry=None):
	return mark_campus_admin_inquiry_completed_data(inquiry=inquiry)


@frappe.whitelist()
def campus_admin_mark_inquiry_no_show(inquiry=None):
	return mark_campus_admin_inquiry_no_show_data(inquiry=inquiry)


@frappe.whitelist()
def campus_admin_mark_inquiry_cancelled(inquiry=None):
	return mark_campus_admin_inquiry_cancelled_data(inquiry=inquiry)


@frappe.whitelist()
def campus_admin_reopen_inquiry(inquiry=None):
	return reopen_campus_admin_inquiry_data(inquiry=inquiry)


@frappe.whitelist()
def campus_admin_mark_inquiry_follow_up(inquiry=None):
	return mark_campus_admin_inquiry_follow_up_data(inquiry=inquiry)


@frappe.whitelist()
def campus_admin_mark_inquiry_further_trial_booked(inquiry=None):
	return mark_campus_admin_inquiry_further_trial_booked_data(inquiry=inquiry)


@frappe.whitelist()
def campus_admin_get_conversion_sessions(inquiry=None, start_date=None, course=None):
	return get_campus_admin_conversion_sessions_data(inquiry=inquiry, start_date=start_date, course=course)


@frappe.whitelist()
def campus_admin_get_linkable_enrollments(inquiry=None):
	return get_campus_admin_linkable_enrollments_data(inquiry=inquiry)


@frappe.whitelist()
def campus_admin_convert_inquiry(inquiry=None, course_session=None, internal_note=None):
	return convert_campus_admin_inquiry_data(
		inquiry=inquiry,
		course_session=course_session,
		internal_note=internal_note,
	)


@frappe.whitelist()
def campus_admin_link_inquiry_enrollment(inquiry=None, enrollment=None):
	return link_campus_admin_inquiry_enrollment_data(inquiry=inquiry, enrollment=enrollment)


@frappe.whitelist()
def campus_admin_mark_inquiry_inactive(inquiry=None, inactive_reason=None):
	return mark_campus_admin_inquiry_inactive_data(inquiry=inquiry, inactive_reason=inactive_reason)


@frappe.whitelist()
def campus_admin_reschedule_inquiry(inquiry=None, payload=None):
	frappe.throw("Trial lesson scheduling is managed by School Admin.", frappe.PermissionError)


@frappe.whitelist()
def campus_admin_assign_inquiry_course_session(inquiry=None, course_session=None):
	frappe.throw("Trial lesson scheduling is managed by School Admin.", frappe.PermissionError)


@frappe.whitelist()
def campus_admin_get_store_orders(status=None, query=None, limit=160, campus=None, start=0):
	from qas_custom.services.material_orders import get_school_admin_store_orders_data
	return get_school_admin_store_orders_data(status, query, limit, campus, start, campus_admin=True)


@frappe.whitelist()
def campus_admin_get_store_order(order=None):
	from qas_custom.services.material_orders import get_school_admin_store_order_data
	return get_school_admin_store_order_data(order, campus_admin=True)


@frappe.whitelist()
def campus_admin_update_store_order_status(order=None, status=None, reason=None):
	from qas_custom.services.support_view import reject_support_view_write
	reject_support_view_write()
	from qas_custom.services.material_orders import update_school_admin_store_order_status_data
	return update_school_admin_store_order_status_data(order, status, reason, campus_admin=True)


@frappe.whitelist()
def campus_admin_retry_store_order_notification(order=None):
	from qas_custom.services.support_view import reject_support_view_write
	reject_support_view_write()
	from qas_custom.services.material_orders import retry_school_admin_store_order_notification_data
	return retry_school_admin_store_order_notification_data(order, campus_admin=True)
