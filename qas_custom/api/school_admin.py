import frappe

from qas_custom.services.term_generation_jobs import (
	get_school_admin_term_generation_job_data,
	start_school_admin_term_generation_job_data,
)

from qas_custom.services.school_admin_timetable_export import export_school_admin_timetable_data
from qas_custom.services.parent_contact_export import (
	export_school_admin_parent_contacts_data,
	get_school_admin_parent_contact_export_options_data,
	get_school_admin_parent_contact_export_summary_data,
)

from qas_custom.services.workshops import (
	activate_school_admin_workshop_enrollment_data,
	cancel_school_admin_workshop_enrollment_data,
	consolidate_school_admin_invoices_data,
	consolidate_school_admin_workshop_invoices_data,
	create_school_admin_workshop_enrollment_data,
	create_school_admin_workshop_invoice_data,
	duplicate_school_admin_workshop_offering_data,
	get_school_admin_workshop_offering_data,
	get_school_admin_workshop_offerings_data,
	get_school_admin_workshop_session_data,
	save_school_admin_workshop_offering_data,
	update_school_admin_workshop_attendance_data,
)
from qas_custom.services.workshop_pricing_rules import (
	get_school_admin_workshop_bundle_discounts_data,
	save_school_admin_workshop_bundle_discount_data,
)
from qas_custom.services.invoice_discount_templates import (
	get_school_admin_invoice_discount_templates_data,
	save_school_admin_invoice_discount_template_data,
)

from qas_custom.services.parent_classroom_messages import get_school_admin_parent_classroom_messages_data

from qas_custom.services.payment_collection_requests import (
	get_school_admin_payment_requests_data,
	resolve_school_admin_payment_request_data,
)

from qas_custom.services.announcements import (
	archive_school_admin_announcement_data,
	clear_school_admin_announcement_image_data,
	get_school_admin_announcement_data,
	get_school_admin_announcements_data,
	publish_school_admin_announcement_data,
	save_school_admin_announcement_data,
	search_school_admin_announcement_students_data,
	upload_school_admin_announcement_inline_image_data,
	upload_school_admin_announcement_image_data,
)
from qas_custom.services.parent_emails import (
	export_school_admin_term_parent_emails_data,
	get_school_admin_parent_email_audience_options_data,
	get_school_admin_parent_email_data,
	get_school_admin_parent_emails_data,
	get_school_admin_term_parent_email_export_summary_data,
	preview_school_admin_parent_email_recipients_data,
	retry_school_admin_parent_email_failures_data,
	save_school_admin_parent_email_data,
	send_school_admin_parent_email_data,
	upload_school_admin_parent_email_inline_image_data,
)
from qas_custom.services.teacher_training import (
	delete_school_admin_training_article_data,
	get_school_admin_training_article_data,
	get_school_admin_training_articles_data,
	publish_school_admin_training_article_data,
	save_school_admin_training_article_data,
	unpublish_school_admin_training_article_data,
	upload_school_admin_training_inline_image_data,
)
from qas_custom.services.material_orders import (
	create_school_admin_store_order_data,
	get_school_admin_store_product_categories_data,
	get_school_admin_store_order_data,
	get_school_admin_store_order_options_data,
	get_school_admin_store_orders_data,
	get_school_admin_store_product_data,
	get_school_admin_store_products_data,
	save_school_admin_store_product_category_data,
	delete_school_admin_store_product_category_data,
	save_school_admin_store_product_data,
	update_school_admin_store_order_status_data,
	retry_school_admin_store_order_notification_data,
	delete_school_admin_store_product_data,
	upload_school_admin_store_product_image_data,
	upload_school_admin_store_product_video_data,
	delete_school_admin_store_product_video_data,
)
from qas_custom.services.support_view import create_support_view_token, get_support_view_targets
from qas_custom.services.school_admin_reporting import (
	get_school_admin_active_enrollment_trend_data,
	get_school_admin_daily_teacher_report_data,
	get_school_admin_teacher_trial_conversion_report_data,
	get_school_admin_term_paid_invoice_summary_data,
	get_school_admin_voucher_report_data,
	get_school_admin_reporting_family_detail_data,
	export_school_admin_reporting_families_data,
	get_school_admin_reporting_rows_data,
	get_school_admin_reporting_snapshot_data,
	start_school_admin_reporting_generation_data,
)
from qas_custom.services.school_admin_import import (
	get_import_run_data,
	get_import_runs_data,
	get_operation_report_data,
	get_operation_reports_data,
	preview_enrollment_change_data,
	preview_enrollment_cancellation_import_data,
	preview_enrollment_import_data,
	preview_invoice_enrollment_reset_data,
	preview_parent_student_import_data,
	preview_store_credit_import_data,
	preview_trial_inquiry_import_data,
	run_enrollment_change_data,
	run_enrollment_cancellation_import_data,
	run_enrollment_import_data,
	run_invoice_enrollment_reset_data,
	run_parent_student_import_data,
	run_store_credit_import_data,
	run_trial_inquiry_import_data,
)
from qas_custom.services.school_admin_trial_export import export_school_admin_trial_inquiries_data
from qas_custom.services.google_conversion_sync import (
	get_school_admin_google_conversion_sync_events_data,
	retry_school_admin_google_conversion_sync_event_data,
	validate_school_admin_google_conversion_sync_data,
)
from qas_custom.services.term_overdue_invoice_reminders import (
	get_term_overdue_invoice_reminder_job_data,
	get_term_overdue_invoice_reminder_preview_data,
	start_term_overdue_invoice_reminder_job_data,
)
from qas_custom.services.school_admin import (
	get_school_admin_trial_payment_link_data,
	prepare_school_admin_trial_payment_data,
	send_school_admin_trial_payment_link_data,
	update_school_admin_student_data,
	update_school_admin_parent_data,
	correct_school_admin_parent_email_data,
	update_school_admin_course_data,
	set_school_admin_student_status_data,
	set_school_admin_parent_status_data,
	set_school_admin_course_status_data,
	get_school_admin_students_data,
	get_school_admin_parents_data,
	get_school_admin_courses_data,
	delete_school_admin_term_data,
	delete_school_admin_student_data,
	delete_school_admin_parent_data,
	delete_school_admin_course_data,
	create_school_admin_student_data,
	create_school_admin_parent_data,
	create_school_admin_course_data,
	add_school_admin_inquiry_note_data,
	adjust_school_admin_store_credit_data,
	activate_school_admin_enrollment_data,
	bulk_school_admin_invoice_action_data,
	cancel_school_admin_makeup_booking_data,
	cancel_school_admin_unused_makeup_voucher_data,
	cancel_school_admin_invoice_data,
	reopen_school_admin_unpaid_invoice_data,
	convert_school_admin_inquiry_data,
	create_school_admin_enrollment_data,
	create_school_admin_enrollment_attendance_data,
	create_school_admin_enrollment_invoice_data,
	continue_school_admin_enrollment_to_term_data,
	create_school_admin_family_attendance_data,
	create_school_admin_family_invoice_data,
	create_school_admin_course_session_attendance_data,
	create_school_admin_manual_invoice_data,
	create_school_admin_replacement_trial_invoice_data,
	create_school_admin_term_invoices_data,
	create_school_admin_term_attendance_data,
	create_school_admin_term_data,
	create_school_admin_weekly_timeslot_data,
	delete_school_admin_draft_invoice_data,
	delete_school_admin_enrollment_data,
	delete_school_admin_setup_record_data,
	end_school_admin_enrollment_data,
	generate_school_admin_course_sessions_data,
	get_school_admin_conversion_sessions_data,
	get_school_admin_course_session_data,
	get_school_admin_session_photo_content_data,
	get_school_admin_session_photo_preview_content_data,
	get_school_admin_session_video_content_data,
	get_school_admin_course_sessions_data,
	get_school_admin_csrf_token_data,
	get_school_admin_bulk_invoice_submit_job_data,
	get_school_admin_dashboard_data,
	get_school_admin_enrollment_data,
	get_school_admin_enrollments_data,
	get_school_admin_family_attendance_data,
	get_school_admin_family_data,
	get_school_admin_inquiries_data,
	get_school_admin_inquiry_data,
	get_school_admin_invoice_data,
	set_school_admin_invoice_payment_plan_data,
	get_school_admin_invoices_data,
	get_school_admin_invoice_settings_data,
	get_school_admin_invoice_items_data,
	get_school_admin_leave_options_data,
	get_school_admin_me_data,
	get_school_admin_redeemable_sessions_data,
	get_school_admin_setup_records_data,
	get_school_admin_store_credit_data,
	get_school_admin_teacher_revenue_share_sessions_data,
	get_school_admin_term_data,
	get_school_admin_terms_data,
	get_school_admin_teacher_directory_data,
	get_school_admin_teacher_email_export_data,
	get_school_admin_vouchers_data,
	issue_school_admin_manual_makeup_voucher_data,
	get_school_admin_weekly_timeslot_data,
	get_school_admin_weekly_timeslots_data,
	link_school_admin_inquiry_enrollment_data,
	verify_school_admin_trial_referral_data,
	release_school_admin_trial_referral_data,
	recognise_school_admin_converted_referral_data,
	mark_school_admin_invoice_paid_data,
	start_school_admin_bulk_invoice_submit_job_data,
	mark_school_admin_inquiry_completed_data,
	mark_school_admin_inquiry_follow_up_data,
	mark_school_admin_inquiry_inactive_data,
	mark_school_admin_inquiry_no_show_data,
	populate_school_admin_term_data,
	preview_school_admin_replacement_trial_invoice_data,
	reschedule_school_admin_inquiry_data,
	redeem_school_admin_voucher_data,
	resend_school_admin_invoice_data,
	send_school_admin_tuition_payment_email_data,
	send_school_admin_trial_class_reminder_data,
	save_school_admin_setup_record_data,
	school_admin_global_search_data,
	submit_school_admin_leave_request_data,
	submit_school_admin_invoice_data,
	transfer_school_admin_enrollment_data,
	copy_school_admin_term_data,
	convert_school_admin_school_visit_to_enrollment_data,
	convert_school_admin_school_visit_to_trial_data,
	create_school_admin_school_visit_data,
	create_school_admin_trial_inquiry_data,
	get_school_admin_school_visit_enrollment_sessions_data,
	preview_school_admin_school_visit_enrollment_data,
	update_school_admin_attendance_data,
	update_school_admin_course_session_teacher_data,
	update_school_admin_draft_invoice_data,
	update_school_admin_enrollment_data,
	update_school_admin_inquiry_status_data,
	update_school_admin_inquiry_confirmation_data,
	update_school_admin_invoice_settings_data,
	update_school_admin_voucher_data,
	update_school_admin_weekly_timeslot_data,
	change_school_admin_weekly_timeslot_teacher_data,
)


@frappe.whitelist()
def school_admin_get_payment_requests(status=None, campus=None, query=None, limit=120):
	return get_school_admin_payment_requests_data(status=status, campus=campus, query=query, limit=limit)


@frappe.whitelist()
def school_admin_resolve_payment_request(request_name=None, status=None, resolution_note=None, payment_entry=None, store_credit_entry=None):
	return resolve_school_admin_payment_request_data(
		request_name=request_name,
		status=status,
		resolution_note=resolution_note,
		payment_entry=payment_entry,
		store_credit_entry=store_credit_entry,
	)


@frappe.whitelist()
def school_admin_get_me():
	return get_school_admin_me_data()


@frappe.whitelist()
def school_admin_get_csrf_token():
	return get_school_admin_csrf_token_data()


@frappe.whitelist()
def school_admin_get_support_view_targets(target_type=None, query=None, limit=50):
	return get_support_view_targets(target_type=target_type, query=query, limit=limit)


@frappe.whitelist()
def school_admin_create_support_view_token(target_type=None, target=None, reason=None):
	return create_support_view_token(target_type=target_type, target=target, reason=reason)


@frappe.whitelist()
def school_admin_get_teacher_email_export(scope="active"):
	return get_school_admin_teacher_email_export_data(scope=scope)


@frappe.whitelist()
def school_admin_get_teacher_directory(query=None, limit=300):
	return get_school_admin_teacher_directory_data(query=query, limit=limit)


@frappe.whitelist()
def school_admin_get_dashboard():
	return get_school_admin_dashboard_data()


@frappe.whitelist()
def school_admin_get_parent_classroom_messages(
	query=None,
	from_date=None,
	to_date=None,
	teacher=None,
	student=None,
	campus=None,
	category=None,
	status=None,
	limit_start=0,
	limit=100,
):
	return get_school_admin_parent_classroom_messages_data(
		query=query,
		from_date=from_date,
		to_date=to_date,
		teacher=teacher,
		student=student,
		campus=campus,
		category=category,
		status=status,
		limit_start=limit_start,
		limit=limit,
	)


@frappe.whitelist()
def school_admin_get_announcements(status=None, limit=80):
	return get_school_admin_announcements_data(status=status, limit=limit)


@frappe.whitelist()
def school_admin_search_announcement_students(query=None, limit=20):
	return search_school_admin_announcement_students_data(query=query, limit=limit)


@frappe.whitelist()
def school_admin_get_announcement(announcement=None):
	return get_school_admin_announcement_data(announcement=announcement)


@frappe.whitelist()
def school_admin_save_announcement(announcement=None, payload=None):
	return save_school_admin_announcement_data(announcement=announcement, payload=payload)


@frappe.whitelist()
def school_admin_upload_announcement_image(announcement=None):
	return upload_school_admin_announcement_image_data(announcement=announcement)


@frappe.whitelist()
def school_admin_upload_announcement_inline_image(announcement=None):
	return upload_school_admin_announcement_inline_image_data(announcement=announcement)


@frappe.whitelist()
def school_admin_clear_announcement_image(announcement=None):
	return clear_school_admin_announcement_image_data(announcement=announcement)


@frappe.whitelist()
def school_admin_publish_announcement(announcement=None, payload=None):
	return publish_school_admin_announcement_data(announcement=announcement, payload=payload)


@frappe.whitelist()
def school_admin_archive_announcement(announcement=None):
	return archive_school_admin_announcement_data(announcement=announcement)


@frappe.whitelist()
def school_admin_get_parent_emails(status=None, limit=100):
	return get_school_admin_parent_emails_data(status=status, limit=limit)


@frappe.whitelist()
def school_admin_get_parent_email(parent_email=None):
	return get_school_admin_parent_email_data(parent_email=parent_email)


@frappe.whitelist()
def school_admin_save_parent_email(parent_email=None, payload=None):
	return save_school_admin_parent_email_data(parent_email=parent_email, payload=payload)


@frappe.whitelist()
def school_admin_upload_parent_email_inline_image(parent_email=None):
	return upload_school_admin_parent_email_inline_image_data(parent_email=parent_email)


@frappe.whitelist()
def school_admin_get_parent_email_audience_options(session_date=None):
	return get_school_admin_parent_email_audience_options_data(session_date=session_date)


@frappe.whitelist()
def school_admin_preview_parent_email_recipients(parent_email=None):
	return preview_school_admin_parent_email_recipients_data(parent_email=parent_email)


@frappe.whitelist()
def school_admin_send_parent_email(parent_email=None, preview_token=None, selected_parents=None):
	return send_school_admin_parent_email_data(
		parent_email=parent_email,
		preview_token=preview_token,
		selected_parents=selected_parents,
	)


@frappe.whitelist()
def school_admin_retry_parent_email_failures(parent_email=None):
	return retry_school_admin_parent_email_failures_data(parent_email=parent_email)


@frappe.whitelist()
def school_admin_get_training_articles(status=None, limit=120):
	return get_school_admin_training_articles_data(status=status, limit=limit)


@frappe.whitelist()
def school_admin_get_training_article(article=None):
	return get_school_admin_training_article_data(article=article)


@frappe.whitelist()
def school_admin_save_training_article(article=None, payload=None):
	return save_school_admin_training_article_data(article=article, payload=payload)


@frappe.whitelist()
def school_admin_publish_training_article(article=None, payload=None):
	return publish_school_admin_training_article_data(article=article, payload=payload)


@frappe.whitelist()
def school_admin_unpublish_training_article(article=None):
	return unpublish_school_admin_training_article_data(article=article)


@frappe.whitelist()
def school_admin_delete_training_article(article=None):
	return delete_school_admin_training_article_data(article=article)


@frappe.whitelist()
def school_admin_upload_training_inline_image(article=None):
	return upload_school_admin_training_inline_image_data(article=article)


@frappe.whitelist()
def school_admin_get_store_products(active=None, query=None, limit=160):
	return get_school_admin_store_products_data(active=active, query=query, limit=limit)


@frappe.whitelist()
def school_admin_get_store_product_categories(active=None, query=None, limit=160):
	return get_school_admin_store_product_categories_data(active=active, query=query, limit=limit)


@frappe.whitelist()
def school_admin_get_store_product(product=None):
	return get_school_admin_store_product_data(product=product)


@frappe.whitelist()
def school_admin_save_store_product(product=None, payload=None):
	return save_school_admin_store_product_data(product=product, payload=payload)


@frappe.whitelist(methods=["POST"])
def school_admin_delete_store_product_category(category=None, modified=None):
	return delete_school_admin_store_product_category_data(category=category, modified=modified)


@frappe.whitelist()
def school_admin_save_store_product_category(category=None, payload=None):
	return save_school_admin_store_product_category_data(category=category, payload=payload)


@frappe.whitelist()
def school_admin_upload_store_product_image(product=None, purpose=None):
	return upload_school_admin_store_product_image_data(product=product, purpose=purpose)


@frappe.whitelist()
def school_admin_get_store_orders(status=None, query=None, limit=160, campus=None, start=0):
	return get_school_admin_store_orders_data(status=status, query=query, limit=limit, campus=campus, start=start)


@frappe.whitelist()
def school_admin_get_store_order(order=None):
	return get_school_admin_store_order_data(order=order)


@frappe.whitelist()
def school_admin_get_store_order_options(parent=None):
	return get_school_admin_store_order_options_data(parent=parent)


@frappe.whitelist()
def school_admin_create_store_order(payload=None):
	return create_school_admin_store_order_data(payload=payload)


@frappe.whitelist()
def school_admin_update_store_order_status(order=None, status=None, reason=None):
	return update_school_admin_store_order_status_data(order=order, status=status, reason=reason)


@frappe.whitelist()
def school_admin_global_search(query=None, limit=20):
	return school_admin_global_search_data(query=query, limit=limit)


@frappe.whitelist()
def school_admin_get_family(parent=None, student=None, customer=None, email=None):
	return get_school_admin_family_data(parent=parent, student=student, customer=customer, email=email)


@frappe.whitelist()
def school_admin_get_family_attendance(parent=None, student=None, customer=None, email=None, term=None):
	return get_school_admin_family_attendance_data(parent=parent, student=student, customer=customer, email=email, term=term)


@frappe.whitelist()
def school_admin_get_store_credit(parent=None, customer=None, limit=50):
	return get_school_admin_store_credit_data(parent=parent, customer=customer, limit=limit)


@frappe.whitelist()
def school_admin_preview_parent_student_import(payload=None):
	return preview_parent_student_import_data(payload=payload)


@frappe.whitelist()
def school_admin_run_parent_student_import(payload=None):
	return run_parent_student_import_data(payload=payload)


@frappe.whitelist()
def school_admin_preview_store_credit_import(payload=None):
	return preview_store_credit_import_data(payload=payload)


@frappe.whitelist()
def school_admin_run_store_credit_import(payload=None):
	return run_store_credit_import_data(payload=payload)


@frappe.whitelist()
def school_admin_preview_trial_inquiry_import(payload=None):
	return preview_trial_inquiry_import_data(payload=payload)


@frappe.whitelist()
def school_admin_run_trial_inquiry_import(payload=None):
	return run_trial_inquiry_import_data(payload=payload)


@frappe.whitelist()
def school_admin_preview_enrollment_import(payload=None):
	return preview_enrollment_import_data(payload=payload)


@frappe.whitelist()
def school_admin_run_enrollment_import(payload=None):
	return run_enrollment_import_data(payload=payload)


@frappe.whitelist()
def school_admin_preview_enrollment_cancellation_import(payload=None):
	return preview_enrollment_cancellation_import_data(payload=payload)


@frappe.whitelist()
def school_admin_run_enrollment_cancellation_import(payload=None):
	return run_enrollment_cancellation_import_data(payload=payload)


@frappe.whitelist()
def school_admin_preview_enrollment_change(payload=None):
	return preview_enrollment_change_data(payload=payload)


@frappe.whitelist()
def school_admin_run_enrollment_change(payload=None):
	return run_enrollment_change_data(payload=payload)


@frappe.whitelist()
def school_admin_preview_invoice_enrollment_reset(payload=None):
	return preview_invoice_enrollment_reset_data(payload=payload)


@frappe.whitelist()
def school_admin_run_invoice_enrollment_reset(payload=None):
	return run_invoice_enrollment_reset_data(payload=payload)


@frappe.whitelist()
def school_admin_get_import_runs(import_type=None, limit=20):
	return get_import_runs_data(import_type=import_type, limit=limit)


@frappe.whitelist()
def school_admin_get_import_run(import_run=None):
	return get_import_run_data(import_run=import_run)


@frappe.whitelist()
def school_admin_get_operation_reports(report_type=None, source=None, limit=20):
	return get_operation_reports_data(report_type=report_type, source=source, limit=limit)


@frappe.whitelist()
def school_admin_get_operation_report(operation_report=None):
	return get_operation_report_data(operation_report=operation_report)


@frappe.whitelist()
def school_admin_get_reporting_snapshot(term=None):
	return get_school_admin_reporting_snapshot_data(term=term)


@frappe.whitelist()
def school_admin_export_timetable(term=None):
	return export_school_admin_timetable_data(term=term)


@frappe.whitelist()
def school_admin_get_term_parent_email_export_summary(term=None):
	return get_school_admin_term_parent_email_export_summary_data(term=term)


@frappe.whitelist()
def school_admin_export_term_parent_emails(term=None):
	return export_school_admin_term_parent_emails_data(term=term)


@frappe.whitelist()
def school_admin_get_parent_contact_export_options(scope_type=None, term=None, query=None, limit=200, session_date=None):
	return get_school_admin_parent_contact_export_options_data(
		scope_type=scope_type,
		term=term,
		query=query,
		limit=limit,
		session_date=session_date,
	)


@frappe.whitelist()
def school_admin_get_parent_contact_export_summary(scope_type=None, scope_name=None, term=None, session_date=None, teacher=None):
	return get_school_admin_parent_contact_export_summary_data(
		scope_type=scope_type,
		scope_name=scope_name,
		term=term,
		session_date=session_date,
		teacher=teacher,
	)


@frappe.whitelist()
def school_admin_export_parent_contacts(scope_type=None, scope_name=None, term=None, session_date=None, teacher=None):
	return export_school_admin_parent_contacts_data(
		scope_type=scope_type,
		scope_name=scope_name,
		term=term,
		session_date=session_date,
		teacher=teacher,
	)


@frappe.whitelist()
def school_admin_start_reporting_generation(term=None):
	return start_school_admin_reporting_generation_data(term=term)


@frappe.whitelist()
def school_admin_get_reporting_rows(
	term=None,
	report_type=None,
	attendance=None,
	invoice=None,
	campus=None,
	teacher=None,
	query=None,
	page=1,
	page_length=50,
	day_of_week=None,
	debt_type=None,
):
	return get_school_admin_reporting_rows_data(
		term=term,
		report_type=report_type,
		attendance=attendance,
		invoice=invoice,
		campus=campus,
		teacher=teacher,
		query=query,
		page=page,
		page_length=page_length,
		day_of_week=day_of_week,
		debt_type=debt_type,
	)


@frappe.whitelist()
def school_admin_export_reporting_families(term=None, attendance=None, invoice=None, query=None, day_of_week=None, debt_type=None):
	payload = export_school_admin_reporting_families_data(term=term, attendance=attendance, invoice=invoice, query=query, day_of_week=day_of_week, debt_type=debt_type)
	frappe.local.response.filename = payload["filename"]
	frappe.local.response.filecontent = payload["content"]
	frappe.local.response.content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
	frappe.local.response.type = "download"



@frappe.whitelist()
def school_admin_get_reporting_family_detail(row=None):
	return get_school_admin_reporting_family_detail_data(row=row)


@frappe.whitelist()
def school_admin_get_voucher_report(status=None, query=None, page=1, page_length=50):
	return get_school_admin_voucher_report_data(
		status=status,
		query=query,
		page=page,
		page_length=page_length,
	)


@frappe.whitelist()
def school_admin_get_term_paid_invoice_summary(term=None):
	return get_school_admin_term_paid_invoice_summary_data(term=term)


@frappe.whitelist()
def school_admin_get_active_enrollment_trend(term=None, campus=None):
	return get_school_admin_active_enrollment_trend_data(term=term, campus=campus)


@frappe.whitelist()
def school_admin_get_teacher_trial_conversion_report(term=None):
	return get_school_admin_teacher_trial_conversion_report_data(term=term)


@frappe.whitelist()
def school_admin_get_daily_teacher_report(session_date=None, campus=None):
	return get_school_admin_daily_teacher_report_data(session_date=session_date, campus=campus)


@frappe.whitelist()
def school_admin_get_parents(query=None, status=None, limit=120):
	return get_school_admin_parents_data(query=query, status=status, limit=limit)


@frappe.whitelist()
def school_admin_create_parent(payload=None):
	return create_school_admin_parent_data(payload=payload)


@frappe.whitelist()
def school_admin_update_parent(parent=None, payload=None):
	return update_school_admin_parent_data(parent=parent, payload=payload)


@frappe.whitelist()
def school_admin_correct_parent_email(parent=None, email=None):
	return correct_school_admin_parent_email_data(parent=parent, email=email)


@frappe.whitelist()
def school_admin_set_parent_status(parent=None, status=None):
	return set_school_admin_parent_status_data(parent=parent, status=status)


@frappe.whitelist()
def school_admin_delete_parent(parent=None):
	return delete_school_admin_parent_data(parent=parent)


@frappe.whitelist()
def school_admin_get_students(parent=None, query=None, status=None, limit=120):
	return get_school_admin_students_data(parent=parent, query=query, status=status, limit=limit)


@frappe.whitelist()
def school_admin_create_student(payload=None):
	return create_school_admin_student_data(payload=payload)


@frappe.whitelist()
def school_admin_update_student(student=None, payload=None):
	return update_school_admin_student_data(student=student, payload=payload)


@frappe.whitelist()
def school_admin_set_student_status(student=None, status=None):
	return set_school_admin_student_status_data(student=student, status=status)


@frappe.whitelist()
def school_admin_delete_student(student=None):
	return delete_school_admin_student_data(student=student)


@frappe.whitelist()
def school_admin_get_courses(query=None, status=None, limit=120):
	return get_school_admin_courses_data(query=query, status=status, limit=limit)


@frappe.whitelist()
def school_admin_get_invoice_items(query=None, limit=120):
	return get_school_admin_invoice_items_data(query=query, limit=limit)


@frappe.whitelist()
def school_admin_create_course(payload=None):
	return create_school_admin_course_data(payload=payload)


@frappe.whitelist()
def school_admin_update_course(course=None, payload=None):
	return update_school_admin_course_data(course=course, payload=payload)


@frappe.whitelist()
def school_admin_set_course_status(course=None, status=None):
	return set_school_admin_course_status_data(course=course, status=status)


@frappe.whitelist()
def school_admin_delete_course(course=None):
	return delete_school_admin_course_data(course=course)


@frappe.whitelist()
def school_admin_get_invoice_settings():
	return get_school_admin_invoice_settings_data()


@frappe.whitelist()
def school_admin_update_invoice_settings(payload=None):
	return update_school_admin_invoice_settings_data(payload=payload)


@frappe.whitelist()
def school_admin_get_setup_records(record_type=None, query=None, status=None, limit=120):
	return get_school_admin_setup_records_data(record_type=record_type, query=query, status=status, limit=limit)


@frappe.whitelist()
def school_admin_save_setup_record(record_type=None, name=None, payload=None):
	return save_school_admin_setup_record_data(record_type=record_type, name=name, payload=payload)


@frappe.whitelist()
def school_admin_delete_setup_record(record_type=None, name=None):
	return delete_school_admin_setup_record_data(record_type=record_type, name=name)


@frappe.whitelist()
def school_admin_adjust_store_credit(parent=None, customer=None, amount=0, reason=None, notes=None):
	return adjust_school_admin_store_credit_data(
		parent=parent,
		customer=customer,
		amount=amount,
		reason=reason,
		notes=notes,
	)


@frappe.whitelist()
def school_admin_get_inquiries(status=None, inquiry_type=None, confirmation_status=None, campus=None, from_date=None, to_date=None, queue=None, query=None, limit_start=0, limit=80):
	return get_school_admin_inquiries_data(
		status=status,
		inquiry_type=inquiry_type,
		confirmation_status=confirmation_status,
		campus=campus,
		from_date=from_date,
		to_date=to_date,
		queue=queue,
		query=query,
		limit_start=limit_start,
		limit=limit,
	)


@frappe.whitelist()
def school_admin_get_inquiry(inquiry=None):
	return get_school_admin_inquiry_data(inquiry=inquiry)


@frappe.whitelist()
def school_admin_export_trial_inquiries(from_date=None, to_date=None):
	return export_school_admin_trial_inquiries_data(from_date=from_date, to_date=to_date)


@frappe.whitelist()
def school_admin_get_google_conversion_sync_events(status=None, limit_start=0, limit=50):
	return get_school_admin_google_conversion_sync_events_data(
		status=status,
		limit_start=limit_start,
		limit=limit,
	)


@frappe.whitelist()
def school_admin_retry_google_conversion_sync_event(event=None):
	return retry_school_admin_google_conversion_sync_event_data(event=event)


@frappe.whitelist()
def school_admin_validate_google_conversion_sync():
	return validate_school_admin_google_conversion_sync_data()


@frappe.whitelist()
def school_admin_create_trial_inquiry(payload=None):
	return create_school_admin_trial_inquiry_data(payload=payload)


@frappe.whitelist()
def school_admin_create_school_visit(payload=None):
	return create_school_admin_school_visit_data(payload=payload)


@frappe.whitelist()
def school_admin_convert_school_visit_to_trial(inquiry=None, payload=None):
	return convert_school_admin_school_visit_to_trial_data(inquiry=inquiry, payload=payload)


@frappe.whitelist()
def school_admin_get_school_visit_enrollment_sessions(inquiry=None, start_date=None, course=None, campus=None):
	return get_school_admin_school_visit_enrollment_sessions_data(
		inquiry=inquiry,
		start_date=start_date,
		course=course,
		campus=campus,
	)


@frappe.whitelist()
def school_admin_preview_school_visit_enrollment(inquiry=None, payload=None):
	return preview_school_admin_school_visit_enrollment_data(inquiry=inquiry, payload=payload)


@frappe.whitelist()
def school_admin_convert_school_visit_to_enrollment(inquiry=None, payload=None):
	return convert_school_admin_school_visit_to_enrollment_data(inquiry=inquiry, payload=payload)


@frappe.whitelist()
def school_admin_add_inquiry_note(inquiry=None, note=None):
	return add_school_admin_inquiry_note_data(inquiry=inquiry, note=note)


@frappe.whitelist()
def school_admin_send_trial_class_reminder(inquiry=None):
	return send_school_admin_trial_class_reminder_data(inquiry=inquiry)


@frappe.whitelist()
def school_admin_update_inquiry_status(inquiry=None, status=None):
	return update_school_admin_inquiry_status_data(inquiry=inquiry, status=status)


@frappe.whitelist()
def school_admin_update_inquiry_confirmation(
	inquiry=None,
	confirmation_status=None,
	expected_course_session=None,
	expected_campus=None,
	expected_appointment_date=None,
	expected_appointment_time=None,
):
	return update_school_admin_inquiry_confirmation_data(
		inquiry=inquiry,
		confirmation_status=confirmation_status,
		expected_course_session=expected_course_session,
		expected_campus=expected_campus,
		expected_appointment_date=expected_appointment_date,
		expected_appointment_time=expected_appointment_time,
	)


@frappe.whitelist(methods=["POST"])
def school_admin_send_trial_payment_link(inquiry=None):
	return send_school_admin_trial_payment_link_data(inquiry=inquiry)


@frappe.whitelist(methods=["GET"])
def school_admin_get_trial_payment_link(inquiry=None):
	return get_school_admin_trial_payment_link_data(inquiry=inquiry)


@frappe.whitelist(methods=["POST"])
def school_admin_prepare_trial_payment(inquiry=None):
	return prepare_school_admin_trial_payment_data(inquiry=inquiry)


@frappe.whitelist()
def school_admin_mark_inquiry_completed(inquiry=None):
	return mark_school_admin_inquiry_completed_data(inquiry=inquiry)


@frappe.whitelist()
def school_admin_mark_inquiry_no_show(inquiry=None):
	return mark_school_admin_inquiry_no_show_data(inquiry=inquiry)


@frappe.whitelist()
def school_admin_mark_inquiry_follow_up(inquiry=None):
	return mark_school_admin_inquiry_follow_up_data(inquiry=inquiry)


@frappe.whitelist()
def school_admin_mark_inquiry_inactive(inquiry=None, inactive_reason=None):
	return mark_school_admin_inquiry_inactive_data(inquiry=inquiry, inactive_reason=inactive_reason)


@frappe.whitelist()
def school_admin_reschedule_inquiry(inquiry=None, payload=None):
	return reschedule_school_admin_inquiry_data(inquiry=inquiry, payload=payload)


@frappe.whitelist()
def school_admin_get_conversion_sessions(inquiry=None, start_date=None, course=None, campus=None):
	return get_school_admin_conversion_sessions_data(
		inquiry=inquiry,
		start_date=start_date,
		course=course,
		campus=campus,
	)


@frappe.whitelist()
def school_admin_convert_inquiry(inquiry=None, course_session=None):
	return convert_school_admin_inquiry_data(inquiry=inquiry, course_session=course_session)


@frappe.whitelist()
def school_admin_link_inquiry_enrollment(inquiry=None, enrollment=None):
	return link_school_admin_inquiry_enrollment_data(inquiry=inquiry, enrollment=enrollment)


@frappe.whitelist()
def school_admin_verify_trial_referral(inquiry=None, referring_parent=None):
	return verify_school_admin_trial_referral_data(
		inquiry=inquiry,
		referring_parent=referring_parent,
	)


@frappe.whitelist()
def school_admin_release_trial_referral(inquiry=None):
	return release_school_admin_trial_referral_data(inquiry=inquiry)


@frappe.whitelist()
def school_admin_recognise_converted_referral(inquiry=None, referring_parent=None):
	return recognise_school_admin_converted_referral_data(
		inquiry=inquiry,
		referring_parent=referring_parent,
	)


@frappe.whitelist()
def school_admin_get_invoices(
	status=None,
	customer=None,
	parent=None,
	student=None,
	source=None,
	outstanding_min=None,
	outstanding_max=None,
	limit=80,
):
	return get_school_admin_invoices_data(
		status=status,
		customer=customer,
		parent=parent,
		student=student,
		source=source,
		outstanding_min=outstanding_min,
		outstanding_max=outstanding_max,
		limit=limit,
	)


@frappe.whitelist()
def school_admin_get_invoice(invoice=None):
	return get_school_admin_invoice_data(invoice=invoice)


@frappe.whitelist()
def school_admin_set_invoice_payment_plan(invoice=None, payload=None):
	return set_school_admin_invoice_payment_plan_data(invoice=invoice, payload=payload)


@frappe.whitelist()
def school_admin_get_term_overdue_invoice_reminder_preview(term=None):
	return get_term_overdue_invoice_reminder_preview_data(term=term)


@frappe.whitelist()
def school_admin_start_term_overdue_invoice_reminder_job(payload=None):
	return start_term_overdue_invoice_reminder_job_data(payload=payload)


@frappe.whitelist()
def school_admin_get_term_overdue_invoice_reminder_job(job_id=None):
	return get_term_overdue_invoice_reminder_job_data(job_id=job_id)


@frappe.whitelist()
def school_admin_create_manual_invoice(payload=None):
	return create_school_admin_manual_invoice_data(payload=payload)


@frappe.whitelist()
def school_admin_preview_replacement_trial_invoice(inquiry=None):
	return preview_school_admin_replacement_trial_invoice_data(inquiry=inquiry)


@frappe.whitelist()
def school_admin_create_replacement_trial_invoice(inquiry=None):
	return create_school_admin_replacement_trial_invoice_data(inquiry=inquiry)


@frappe.whitelist()
def school_admin_update_draft_invoice(invoice=None, payload=None):
	return update_school_admin_draft_invoice_data(invoice=invoice, payload=payload)


@frappe.whitelist()
def school_admin_delete_draft_invoice(invoice=None):
	return delete_school_admin_draft_invoice_data(invoice=invoice)


@frappe.whitelist()
def school_admin_submit_invoice(invoice=None, send_notifications=True, payload=None):
	return submit_school_admin_invoice_data(
		invoice=invoice,
		send_notifications=send_notifications,
		payload=payload,
	)


@frappe.whitelist()
def school_admin_resend_invoice(invoice=None):
	return resend_school_admin_invoice_data(invoice=invoice)


@frappe.whitelist(methods=["POST"])
def school_admin_send_tuition_payment_email(invoice=None):
	return send_school_admin_tuition_payment_email_data(invoice=invoice)


@frappe.whitelist()
def school_admin_mark_invoice_paid(invoice=None, payload=None):
	return mark_school_admin_invoice_paid_data(invoice=invoice, payload=payload)


@frappe.whitelist()
def school_admin_cancel_invoice(invoice=None, reason=None, send_notifications=True):
	return cancel_school_admin_invoice_data(invoice=invoice, reason=reason, send_notifications=send_notifications)


@frappe.whitelist()
def school_admin_reopen_unpaid_invoice(invoice=None, reason=None):
	return reopen_school_admin_unpaid_invoice_data(invoice=invoice, reason=reason)


@frappe.whitelist()
def school_admin_bulk_invoice_action(payload=None):
	return bulk_school_admin_invoice_action_data(payload=payload)


@frappe.whitelist()
def school_admin_start_bulk_invoice_submit_job(payload=None):
	return start_school_admin_bulk_invoice_submit_job_data(payload=payload)


@frappe.whitelist()
def school_admin_get_bulk_invoice_submit_job(job_id=None):
	return get_school_admin_bulk_invoice_submit_job_data(job_id=job_id)


@frappe.whitelist()
def school_admin_get_terms(status=None, limit=80):
	return get_school_admin_terms_data(status=status, limit=limit)


@frappe.whitelist()
def school_admin_get_term(term=None):
	return get_school_admin_term_data(term=term)


@frappe.whitelist()
def school_admin_create_term(payload=None):
	return create_school_admin_term_data(payload=payload)


@frappe.whitelist()
def school_admin_copy_term(payload=None):
	return copy_school_admin_term_data(payload=payload)


@frappe.whitelist()
def school_admin_delete_term(term=None):
	return delete_school_admin_term_data(term=term)


@frappe.whitelist()
def school_admin_populate_term(term=None, plan=None):
	return populate_school_admin_term_data(term=term or plan)


@frappe.whitelist()
def school_admin_get_enrollments(
	student=None,
	parent=None,
	course=None,
	term=None,
	enrollment_type=None,
	status=None,
	statuses=None,
	include_inactive_terms=0,
	limit=80,
	query=None,
):
	return get_school_admin_enrollments_data(
		student=student,
		parent=parent,
		course=course,
		term=term,
		enrollment_type=enrollment_type,
		status=status,
		statuses=statuses,
		include_inactive_terms=include_inactive_terms,
		limit=limit,
		query=query,
	)


@frappe.whitelist()
def school_admin_get_enrollment(enrollment=None):
	return get_school_admin_enrollment_data(enrollment=enrollment)


@frappe.whitelist()
def school_admin_create_enrollment(payload=None):
	return create_school_admin_enrollment_data(payload=payload)


@frappe.whitelist()
def school_admin_continue_enrollment_to_term(enrollment=None, payload=None):
	return continue_school_admin_enrollment_to_term_data(enrollment=enrollment, payload=payload)


@frappe.whitelist()
def school_admin_update_enrollment(enrollment=None, payload=None):
	return update_school_admin_enrollment_data(enrollment=enrollment, payload=payload)


@frappe.whitelist()
def school_admin_activate_enrollment(enrollment=None, payload=None):
	return activate_school_admin_enrollment_data(enrollment=enrollment, payload=payload)


@frappe.whitelist()
def school_admin_create_enrollment_attendance(enrollment=None, payload=None):
	return create_school_admin_enrollment_attendance_data(enrollment=enrollment, payload=payload)


@frappe.whitelist()
def school_admin_create_enrollment_invoice(enrollment=None, payload=None):
	return create_school_admin_enrollment_invoice_data(enrollment=enrollment, payload=payload)


@frappe.whitelist()
def school_admin_create_family_attendance(parent=None, customer=None, payload=None):
	return create_school_admin_family_attendance_data(parent=parent, customer=customer, payload=payload)


@frappe.whitelist()
def school_admin_create_family_invoice(parent=None, customer=None, payload=None):
	return create_school_admin_family_invoice_data(parent=parent, customer=customer, payload=payload)


@frappe.whitelist()
def school_admin_create_term_invoices(term=None, payload=None):
	return create_school_admin_term_invoices_data(term=term, payload=payload)


@frappe.whitelist()
def school_admin_create_term_attendance(term=None, payload=None):
	return create_school_admin_term_attendance_data(term=term, payload=payload)


@frappe.whitelist()
def school_admin_start_term_generation_job(term=None, operation=None):
	return start_school_admin_term_generation_job_data(term=term, operation=operation)


@frappe.whitelist()
def school_admin_get_term_generation_job(term=None, operation=None):
	return get_school_admin_term_generation_job_data(term=term, operation=operation)


@frappe.whitelist()
def school_admin_transfer_enrollment(enrollment=None, payload=None):
	return transfer_school_admin_enrollment_data(enrollment=enrollment, payload=payload)


@frappe.whitelist()
def school_admin_end_enrollment(enrollment=None, payload=None):
	return end_school_admin_enrollment_data(enrollment=enrollment, payload=payload)


@frappe.whitelist()
def school_admin_delete_enrollment(enrollment=None):
	return delete_school_admin_enrollment_data(enrollment=enrollment)


@frappe.whitelist()
def school_admin_get_weekly_timeslots(
	term=None,
	course=None,
	campus=None,
	teacher=None,
	status=None,
	include_inactive_terms=0,
	include_inactive_timeslots=0,
	limit=120,
):
	return get_school_admin_weekly_timeslots_data(
		term=term,
		course=course,
		campus=campus,
		teacher=teacher,
		status=status,
		include_inactive_terms=include_inactive_terms,
		include_inactive_timeslots=include_inactive_timeslots,
		limit=limit,
	)


@frappe.whitelist()
def school_admin_get_weekly_timeslot(weekly_timeslot=None):
	return get_school_admin_weekly_timeslot_data(weekly_timeslot=weekly_timeslot)


@frappe.whitelist()
def school_admin_create_weekly_timeslot(payload=None):
	return create_school_admin_weekly_timeslot_data(payload=payload)


@frappe.whitelist()
def school_admin_preview_weekly_timeslot_schedule(weekly_timeslot=None, payload=None):
	from qas_custom.services.school_admin import preview_school_admin_weekly_timeslot_schedule_data
	return preview_school_admin_weekly_timeslot_schedule_data(weekly_timeslot=weekly_timeslot, payload=payload)


@frappe.whitelist()
def school_admin_update_weekly_timeslot(weekly_timeslot=None, payload=None):
	return update_school_admin_weekly_timeslot_data(weekly_timeslot=weekly_timeslot, payload=payload)


@frappe.whitelist()
def school_admin_generate_course_sessions(weekly_timeslot=None, from_date=None, to_date=None):
	return generate_school_admin_course_sessions_data(weekly_timeslot=weekly_timeslot, from_date=from_date, to_date=to_date)


@frappe.whitelist()
def school_admin_get_course_sessions(
	weekly_timeslot=None,
	term=None,
	course=None,
	campus=None,
	teacher=None,
	from_date=None,
	to_date=None,
	status=None,
	include_inactive_terms=0,
	include_inactive_timeslots=0,
	limit=160,
):
	return get_school_admin_course_sessions_data(
		weekly_timeslot=weekly_timeslot,
		term=term,
		course=course,
		campus=campus,
		teacher=teacher,
		status=status,
		from_date=from_date,
		to_date=to_date,
		include_inactive_terms=include_inactive_terms,
		include_inactive_timeslots=include_inactive_timeslots,
		limit=limit,
	)


@frappe.whitelist()
def school_admin_get_course_session(course_session=None):
	return get_school_admin_course_session_data(course_session=course_session)


@frappe.whitelist()
def school_admin_get_course_session_photo(course_session=None, photo_post=None, photo_idx=None):
	payload = get_school_admin_session_photo_content_data(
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
def school_admin_get_course_session_photo_preview(course_session=None, photo_post=None, photo_idx=None):
	payload = get_school_admin_session_photo_preview_content_data(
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
def school_admin_get_course_session_video(course_session=None, video_post=None):
	payload = get_school_admin_session_video_content_data(
		course_session=course_session,
		video_post=video_post,
	)
	frappe.local.response.filename = payload["filename"]
	frappe.local.response.filecontent = payload["content"]
	frappe.local.response.content_type = payload["content_type"]
	frappe.local.response.display_content_as = payload["display_content_as"]
	frappe.local.response.type = "download"


@frappe.whitelist()
def school_admin_update_course_session_teacher(course_session=None, teacher=None, reset_override=0):
	return update_school_admin_course_session_teacher_data(
		course_session=course_session,
		teacher=teacher,
		reset_override=reset_override,
	)


@frappe.whitelist()
def school_admin_change_weekly_timeslot_teacher(weekly_timeslot=None, teacher=None, effective_date=None):
	return change_school_admin_weekly_timeslot_teacher_data(
		weekly_timeslot=weekly_timeslot,
		teacher=teacher,
		effective_date=effective_date,
	)


@frappe.whitelist()
def school_admin_update_attendance(attendance_entry=None, status=None, comments=None):
	return update_school_admin_attendance_data(attendance_entry=attendance_entry, status=status, comments=comments)


@frappe.whitelist()
def school_admin_create_course_session_attendance(course_session=None, payload=None):
	return create_school_admin_course_session_attendance_data(course_session=course_session, payload=payload)


@frappe.whitelist()
def school_admin_get_leave_options(parent=None, student=None):
    return get_school_admin_leave_options_data(parent=parent, student=student)


@frappe.whitelist()
def school_admin_submit_leave_request(parent=None, student=None, course_session=None, reason=None):
    return submit_school_admin_leave_request_data(parent=parent, student=student, course_session=course_session, reason=reason)


@frappe.whitelist()
def school_admin_get_redeemable_sessions(parent=None, voucher_id=None, student=None, course=None):
    return get_school_admin_redeemable_sessions_data(
        parent=parent,
        voucher_id=voucher_id,
        student=student,
        course=course,
    )


@frappe.whitelist()
def school_admin_redeem_voucher(parent=None, voucher_id=None, session_id=None, student=None, reason=None):
    return redeem_school_admin_voucher_data(parent=parent, voucher_id=voucher_id, session_id=session_id, student=student, reason=reason)


@frappe.whitelist()
def school_admin_cancel_makeup_booking(parent=None, voucher_id=None, reason=None, confirm_cancel=0):
	return cancel_school_admin_makeup_booking_data(
		parent=parent,
		voucher_id=voucher_id,
		reason=reason,
		confirm_cancel=confirm_cancel,
	)


@frappe.whitelist()
def school_admin_issue_manual_makeup_voucher(
	parent=None,
	student=None,
	course=None,
	expiry_date=None,
	reason=None,
	notify_parent=1,
):
	return issue_school_admin_manual_makeup_voucher_data(
		parent=parent,
		student=student,
		course=course,
		expiry_date=expiry_date,
		reason=reason,
		notify_parent=notify_parent,
	)


@frappe.whitelist()
def school_admin_cancel_unused_makeup_voucher(parent=None, voucher_id=None, reason=None, confirm_cancel=0):
	return cancel_school_admin_unused_makeup_voucher_data(
		parent=parent,
		voucher_id=voucher_id,
		reason=reason,
		confirm_cancel=confirm_cancel,
	)


@frappe.whitelist()
def school_admin_get_vouchers(student=None, status=None, limit=120):
	return get_school_admin_vouchers_data(student=student, status=status, limit=limit)


@frappe.whitelist()
def school_admin_update_voucher(voucher=None, payload=None):
	return update_school_admin_voucher_data(voucher=voucher, payload=payload)


@frappe.whitelist()
def school_admin_get_teacher_revenue_share_sessions(
	from_date=None,
	to_date=None,
	teacher=None,
	campus=None,
	course=None,
	owned_only=1,
	limit=200,
):
	return get_school_admin_teacher_revenue_share_sessions_data(
		from_date=from_date,
		to_date=to_date,
		teacher=teacher,
		campus=campus,
		course=course,
		owned_only=owned_only,
		limit=limit,
	)


@frappe.whitelist()
def school_admin_get_workshop_offerings(query=None, category=None, campus=None, status=None, limit=120):
	return get_school_admin_workshop_offerings_data(query=query, category=category, campus=campus, status=status, limit=limit)


@frappe.whitelist()
def school_admin_get_workshop_offering(workshop_offering=None):
	return get_school_admin_workshop_offering_data(workshop_offering=workshop_offering)


@frappe.whitelist()
def school_admin_save_workshop_offering(workshop_offering=None, payload=None):
	return save_school_admin_workshop_offering_data(workshop_offering=workshop_offering, payload=payload)


@frappe.whitelist()
def school_admin_duplicate_workshop_offering(workshop_offering=None):
	return duplicate_school_admin_workshop_offering_data(workshop_offering=workshop_offering)


@frappe.whitelist()
def school_admin_get_workshop_bundle_discounts(include_inactive=1):
	return get_school_admin_workshop_bundle_discounts_data(include_inactive=include_inactive)


@frappe.whitelist(methods=["POST"])
def school_admin_save_workshop_bundle_discount(bundle_discount=None, payload=None):
	return save_school_admin_workshop_bundle_discount_data(bundle_discount=bundle_discount, payload=payload)


@frappe.whitelist()
def school_admin_get_invoice_discount_templates(include_inactive=0):
	return get_school_admin_invoice_discount_templates_data(include_inactive=include_inactive)


@frappe.whitelist()
def school_admin_save_invoice_discount_template(discount_template=None, payload=None):
	return save_school_admin_invoice_discount_template_data(
		discount_template=discount_template,
		payload=payload,
	)


@frappe.whitelist()
def school_admin_create_workshop_enrollment(payload=None):
	return create_school_admin_workshop_enrollment_data(payload=payload)


@frappe.whitelist()
def school_admin_activate_workshop_enrollment(workshop_enrollment=None):
	return activate_school_admin_workshop_enrollment_data(workshop_enrollment=workshop_enrollment)


@frappe.whitelist()
def school_admin_cancel_workshop_enrollment(workshop_enrollment=None):
	return cancel_school_admin_workshop_enrollment_data(workshop_enrollment=workshop_enrollment)


@frappe.whitelist()
def school_admin_create_workshop_invoice(workshop_enrollment=None):
	return create_school_admin_workshop_invoice_data(workshop_enrollment=workshop_enrollment)


@frappe.whitelist()
def school_admin_consolidate_workshop_invoices(payload=None):
	return consolidate_school_admin_workshop_invoices_data(payload=payload)


@frappe.whitelist()
def school_admin_consolidate_invoices(payload=None):
	return consolidate_school_admin_invoices_data(payload=payload)


@frappe.whitelist()
def school_admin_get_workshop_session(workshop_session=None):
	return get_school_admin_workshop_session_data(workshop_session=workshop_session)


@frappe.whitelist()
def school_admin_update_workshop_attendance(workshop_session=None, updates=None):
	return update_school_admin_workshop_attendance_data(workshop_session=workshop_session, updates=updates)


@frappe.whitelist()
def school_admin_get_term_enrollment_comparison(source_term=None, target_term=None, include_planned=1, include_inactive=0, enrollment_type="Full-Term"):
	from qas_custom.services.term_enrollment_comparison import get_term_enrollment_comparison
	return get_term_enrollment_comparison(
		source_term=source_term, target_term=target_term, include_planned=include_planned,
		include_inactive=include_inactive, enrollment_type=enrollment_type,
	)


@frappe.whitelist()
def school_admin_get_followups(target_date=None, upcoming=0):
    from qas_custom.services.admin_followups import get_followups
    return get_followups(target_date, upcoming)


@frappe.whitelist(methods=["POST"])
def school_admin_update_followup_contact(key, target_date, contact_status):
    from qas_custom.services.admin_followups import update_contact
    return update_contact(key, target_date, contact_status)


@frappe.whitelist()
def school_admin_get_followup_settings():
    from qas_custom.services.admin_followups import get_settings
    return get_settings()


@frappe.whitelist(methods=["POST"])
def school_admin_save_followup_settings(enabled=0, recipient=None):
    from qas_custom.services.admin_followups import save_settings
    return save_settings(enabled, recipient)


@frappe.whitelist(methods=["POST"])
def school_admin_upload_store_product_video(product=None):
	return upload_school_admin_store_product_video_data(product=product)


@frappe.whitelist(methods=["POST"])
def school_admin_delete_store_product_video(product=None, url=None, modified=None):
	return delete_school_admin_store_product_video_data(product=product, url=url, modified=modified)


@frappe.whitelist()
def school_admin_retry_store_order_notification(order=None):
	return retry_school_admin_store_order_notification_data(order=order)


@frappe.whitelist(methods=["POST"])
def school_admin_delete_store_product(product=None, modified=None):
	return delete_school_admin_store_product_data(product=product, modified=modified)


@frappe.whitelist()
def school_admin_direct_enrollment_sessions(inquiry=None, start_date=None, course=None, campus=None):
	from qas_custom.services.direct_enrollment import session_options

	return session_options(inquiry, start_date, course, campus)


@frappe.whitelist(methods=["POST"])
def school_admin_preview_direct_enrollment(inquiry=None, payload=None):
	from qas_custom.services.direct_enrollment import preview

	return preview(inquiry, payload)


@frappe.whitelist(methods=["POST"])
def school_admin_complete_direct_enrollment(inquiry=None, payload=None):
	from qas_custom.services.direct_enrollment import complete

	return complete(inquiry, payload)


@frappe.whitelist()
def school_admin_update_invoice_due_date(invoice=None, due_date=None):
	from qas_custom.services.school_admin import update_school_admin_invoice_due_date_data
	return update_school_admin_invoice_due_date_data(invoice=invoice, due_date=due_date)


@frappe.whitelist()
def school_admin_get_marketing_notification_settings():
    from qas_custom.services.marketing_notifications import get_settings
    return get_settings()


@frappe.whitelist(methods=["POST"])
def school_admin_save_marketing_notification_settings(enabled=0, recipient=None):
    from qas_custom.services.marketing_notifications import save_settings
    return save_settings(enabled, recipient)


@frappe.whitelist()
def school_admin_get_action_items(kind="enrollment", start=0, limit=30):
    from qas_custom.services.admin_action_items import get_action_items
    return get_action_items(kind, start, limit)


@frappe.whitelist()
def school_admin_get_voucher_transfer_options(parent=None):
    from qas_custom.services.voucher_transfer import get_transfer_options
    return get_transfer_options(parent=parent)


@frappe.whitelist(methods=["POST"])
def school_admin_transfer_vouchers(parent=None, voucher_ids=None, source_course=None, target_course=None, reason=None):
    from qas_custom.services.voucher_transfer import transfer_vouchers
    return transfer_vouchers(parent, voucher_ids, source_course, target_course, reason)


@frappe.whitelist(methods=["POST"])
def school_admin_add_invoiced_trial_referral(inquiry=None, referring_parent=None):
	from qas_custom.services.school_admin import _require_school_admin, get_school_admin_inquiry_data
	from qas_custom.services.trial_referral_rebilling import add_invoiced_trial_referral

	_require_school_admin()
	result = add_invoiced_trial_referral(inquiry, referring_parent)
	return {"detail": get_school_admin_inquiry_data(inquiry), "trial_invoice": result}
