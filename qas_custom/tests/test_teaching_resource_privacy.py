"""Test private resource fields at the service/API boundary without cloud I/O."""
import importlib.util
from datetime import datetime
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


class ResourcePrivacyTests(TestCase):
    def setUp(self):
        self.frappe = ModuleType('frappe')
        self.frappe.db = Mock()
        self.frappe.get_all = Mock(return_value=[])
        self.frappe.get_doc = Mock(return_value=dict(name='R1', title='Lesson', summary='Public', status='Published', modified='v1', admin_note='Internal source'))
        self.frappe.throw = Mock(side_effect=ValueError)
        utils = ModuleType('frappe.utils')
        utils.cint = lambda value: int(value or 0)
        utils.get_datetime = lambda value: value
        utils.now_datetime = datetime.now
        utils.add_days = Mock()
        modules = patch.dict(sys.modules, {'frappe': self.frappe, 'frappe.utils': utils})
        modules.start()
        self.addCleanup(modules.stop)
        path = Path(__file__).parents[1] / 'services/teaching_resources.py'
        spec = importlib.util.spec_from_file_location('_resource_privacy_test', path)
        self.service = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.service)
        self.service.require_user = Mock(return_value=None)
        self.teacher_name_fn = self.service.teacher_name
        self.service.teacher_name = Mock(return_value='TEACHER')
        self.service.teacher_access = Mock(return_value=([{'note': 'Lesson 1'}], 900))

    def test_teacher_detail_never_returns_private_fields_or_queries_tags(self):
        result = self.service.detail('R1')
        self.assertEqual(result['tags'], [])
        self.assertNotIn('admin_note', result)
        self.assertEqual(result['summary'], 'Public')
        self.assertEqual(result['assignments'], [{'note': 'Lesson 1'}])
        self.frappe.db.sql.assert_not_called()
        self.service.teacher_access.assert_called_once_with('R1', 'TEACHER')
        file_call = next(call for call in self.frappe.get_all.call_args_list if call.args[0] == self.service.FILE)
        self.assertNotIn('preview_status', file_call.kwargs['fields'])
        self.assertNotIn('preview_token', file_call.kwargs['fields'])

    def test_admin_detail_returns_note_and_tags(self):
        self.frappe.db.sql.return_value = [SimpleNamespace(tag='Internal label')]
        result = self.service.detail('R1', True)
        self.assertEqual(result['admin_note'], 'Internal source')
        self.assertEqual(result['tags'], ['Internal label'])
        self.service.require_user.assert_called_once_with(True, allow_support=False)

    def test_teacher_tag_filter_cannot_be_used_as_an_oracle(self):
        self.service.resource_access_sql = Mock(return_value="r.status='Published'")
        self.frappe.db.sql.return_value = []
        self.service.catalog({'tag': 'Secret label'})
        query, params = self.frappe.db.sql.call_args.args
        self.assertNotIn('Teaching Resource Tag', query)
        self.assertNotIn('tag', params)
        self.assertNotIn('admin_note', query)

    def test_admin_tag_filter_is_preserved(self):
        self.frappe.db.sql.return_value = []
        self.service.catalog({'tag': 'Internal label'}, admin=True)
        query, params = self.frappe.db.sql.call_args.args
        self.assertIn('Teaching Resource Tag', query)
        self.assertEqual(params['tag'], 'internal label')
        self.service.require_user.assert_called_once_with(True, allow_support=False)

    def save(self, **extra):
        self.doc = SimpleNamespace(name='R1', status='Draft', admin_note='Existing private note', save=Mock())
        self.service.lock_resource = Mock(return_value=self.doc)
        self.service.audit = Mock()
        self.service.detail = Mock(return_value={})
        return self.service.save(dict(name='R1', modified='v1', title='Lesson', summary='Public', **extra))

    def test_admin_note_can_be_saved_and_cleared(self):
        self.save(admin_note=' New source ')
        self.assertEqual(self.doc.admin_note, 'New source')
        self.service.require_user.assert_called_once_with(True)
        self.save(admin_note='')
        self.assertEqual(self.doc.admin_note, '')

    def test_old_admin_clients_preserve_existing_note(self):
        self.save()
        self.assertEqual(self.doc.admin_note, 'Existing private note')

    def test_note_length_is_validated(self):
        with self.assertRaises(ValueError):
            self.save(admin_note='x' * 2001)
        self.doc.save.assert_not_called()

    def test_case_variants_reuse_one_existing_tag_object(self):
        self.frappe.db.get_value.return_value = 'TAG-EXISTING'
        self.frappe.get_doc.side_effect = lambda value: SimpleNamespace(insert=Mock())
        self.save(tags=['Sketching', ' sketching, ', 'SKETCHING'])
        self.frappe.db.get_value.assert_called_once_with(self.service.TAG, {'tag': 'sketching'}, 'name')
        self.frappe.get_doc.assert_called_once_with(dict(doctype=self.service.TAG_LINK, resource='R1', tag='TAG-EXISTING'))

    def test_multiple_tags_in_one_name_are_rejected_before_saving(self):
        with self.assertRaises(ValueError):
            self.save(tags=['Sketching, Animals'])
        self.doc.save.assert_not_called()

    def metadata_cleanup_fixture(self, **changes):
        self.resource = SimpleNamespace(name='R1', status='Draft', save=Mock())
        self.metadata = SimpleNamespace(**dict(dict(name='META', resource='R1', filename='._lesson.mp4', size_bytes=4096, status='Ready', replaces='', save=Mock()), **changes))
        self.service.lock_resource = Mock(return_value=self.resource)
        self.frappe.get_doc.return_value = self.metadata
        self.frappe.db.exists.return_value = False
        self.frappe.log_error = Mock()
        self.service.audit = Mock()
        self.service.detail = Mock(return_value={'files': []})
        self.service.cleanup_file = Mock()
        return dict(resource='R1', modified='v1', files=['META'], confirmation='DELETE METADATA')

    def test_cleanup_only_targets_confirmed_metadata_after_durable_state(self):
        data = self.metadata_cleanup_fixture()
        def remove(name):
            self.assertEqual(name, 'META')
            self.assertEqual(self.metadata.status, 'Retired')
            self.frappe.db.commit.assert_called_once()
        self.service.cleanup_file.side_effect = remove
        result = self.service.cleanup_metadata(data)
        self.assertEqual(result['metadata_cleanup'], {'deleted': 1, 'pending': 0})
        self.service.require_user.assert_called_once_with(True)
        self.service.lock_resource.assert_called_once_with('R1', 'v1')

    def test_real_large_foreign_and_invalid_state_files_cannot_be_cleaned(self):
        for change in [dict(filename='lesson.mp4'), dict(size_bytes=900000000), dict(resource='OTHER'), dict(status='Cancelled')]:
            with self.subTest(change=change):
                data = self.metadata_cleanup_fixture(**change)
                with self.assertRaises(ValueError):
                    self.service.cleanup_metadata(data)
                self.service.cleanup_file.assert_not_called()
                self.metadata.save.assert_not_called()
        self.frappe.db.commit.assert_not_called()

    def test_whole_selection_is_validated_before_any_file_changes(self):
        data = self.metadata_cleanup_fixture()
        real = SimpleNamespace(name='REAL', resource='R1', filename='lesson.pptx', size_bytes=4096, status='Ready')
        self.frappe.get_doc.side_effect = [self.metadata, real]
        data['files'].append('REAL')
        with self.assertRaises(ValueError):
            self.service.cleanup_metadata(data)
        self.metadata.save.assert_not_called()
        self.service.cleanup_file.assert_not_called()

    def test_cleanup_requires_confirmation_and_no_pending_replacement(self):
        data = self.metadata_cleanup_fixture()
        with self.assertRaises(ValueError):
            self.service.cleanup_metadata({**data, 'confirmation': ''})
        self.frappe.db.exists.return_value = True
        with self.assertRaises(ValueError):
            self.service.cleanup_metadata(data)
        self.service.cleanup_file.assert_not_called()

    def test_failed_cloud_cleanup_remains_retryable_and_is_not_reported_deleted(self):
        data = self.metadata_cleanup_fixture()
        self.service.cleanup_file.side_effect = RuntimeError('Storage unavailable')
        result = self.service.cleanup_metadata(data)
        self.assertEqual(result['metadata_cleanup'], {'deleted': 0, 'pending': 1})
        self.assertEqual(self.metadata.status, 'Retired')
        self.frappe.db.rollback.assert_called_once()
        self.frappe.log_error.assert_called_once()

    def test_selected_file_deletion_accepts_normal_large_attachments(self):
        data = self.metadata_cleanup_fixture(filename='lesson.mp4', size_bytes=900000000)
        data['confirmation'] = 'DELETE FILES'
        result = self.service.delete_files(data)
        self.service.cleanup_file.assert_called_once_with('META')
        self.frappe.get_doc.assert_called_once_with(self.service.FILE, 'META')
        self.assertEqual(result['file_deletion'], {'deleted': 1, 'pending': 0, 'unpublished': False})
        self.service.require_user.assert_called_once_with(True)

    def test_selected_deletion_rejects_another_resources_file_before_mutation(self):
        data = self.metadata_cleanup_fixture(filename='lesson.pptx', resource='OTHER')
        data['confirmation'] = 'DELETE FILES'
        with self.assertRaises(ValueError):
            self.service.delete_files(data)
        self.metadata.save.assert_not_called()
        self.service.cleanup_file.assert_not_called()

    def test_deleting_last_published_attachment_restores_draft(self):
        for remaining in [False, True]:
            with self.subTest(remaining=remaining):
                data = self.metadata_cleanup_fixture(filename='lesson.pptx')
                data['confirmation'] = 'DELETE FILES'
                self.resource.status = 'Published'
                self.frappe.db.exists.side_effect = [False, remaining]
                result = self.service.delete_files(data)
                self.assertEqual(self.resource.status, 'Published' if remaining else 'Draft')
                self.assertEqual(result['file_deletion']['unpublished'], not remaining)
                self.assertEqual(self.frappe.db.exists.call_args.args[1]['name'], ['not in', ['META']])

    def test_selected_deletion_failure_reports_pending_and_preserves_retry(self):
        data = self.metadata_cleanup_fixture(filename='lesson.mp4', size_bytes=900000000)
        data['confirmation'] = 'DELETE FILES'
        self.service.cleanup_file.side_effect = RuntimeError('Storage unavailable')
        result = self.service.delete_files(data)
        self.assertEqual(result['file_deletion']['deleted'], 0)
        self.assertEqual(result['file_deletion']['pending'], 1)
        self.assertEqual(self.metadata.status, 'Retired')

    def test_options_only_return_active_teacher_candidates(self):
        self.frappe.get_meta = Mock()
        self.frappe.get_meta.return_value.has_field.return_value = True
        self.service.options()
        teacher_call = next(call for call in self.frappe.get_all.call_args_list if call.args[0] == 'Teacher')
        self.assertEqual(teacher_call.kwargs['filters'], {'status': 'Active'})
        course_call = next(call for call in self.frappe.get_all.call_args_list if call.args[0] == 'Course')
        self.assertEqual(course_call.kwargs['filters'], {'is_makeup_course': 0})

    def test_old_client_cannot_assign_inactive_teacher(self):
        self.frappe.db.exists.return_value = False
        with self.assertRaises(ValueError):
            self.save(teachers=['INACTIVE'])
        self.doc.save.assert_not_called()
        self.frappe.db.exists.assert_called_once_with('Teacher', {'name': 'INACTIVE', 'status': 'Active'})

    def test_active_teacher_can_receive_direct_grant(self):
        self.frappe.db.exists.return_value = True
        self.frappe.get_doc.return_value = SimpleNamespace(insert=Mock())
        self.save(teachers=['ACTIVE'])
        self.doc.save.assert_called_once()
        self.frappe.get_doc.assert_called_once_with(dict(doctype=self.service.GRANT, resource='R1', teacher='ACTIVE'))

    def test_inactive_teacher_cannot_use_existing_grants(self):
        portal = ModuleType('qas_custom.services.teacher_portal')
        portal._require_teacher = Mock(return_value=SimpleNamespace(name='TEACHER'))
        self.frappe.PermissionError = ValueError
        with patch.dict(sys.modules, {'qas_custom.services.teacher_portal': portal}):
            self.frappe.db.get_value.return_value = 'Inactive'
            with self.assertRaises(ValueError):
                self.teacher_name_fn()
            self.frappe.db.get_value.return_value = 'Active'
            self.assertEqual(self.teacher_name_fn(), 'TEACHER')
