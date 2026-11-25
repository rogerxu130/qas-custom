"""Submission trust boundaries, retry semantics and complete-file handover."""
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from qas_custom.services import teaching_resources as resources
from qas_custom.services import teacher_resource_submissions as submissions


class Denied(Exception):
    pass


class TeacherSubmissions(TestCase):
    def setUp(self):
        self.files = [dict(filename='lesson.mp4', size=3, last_modified='123')]
        self.doc = frappe._dict(name='R1', title='Lesson', summary='Description', status='Draft',
            uploaded_by_teacher='TEACHER', submitted_at=None,
            submission_request_id='af0db313-5214-45bc-9942-fbba2cbb32e4',
            submission_files=json.dumps(self.files), admin_note='Private admin note')
        self.doc.save = Mock(); self.doc.insert = Mock()
        self.rows = [frappe._dict(name='F1',filename='lesson.mp4',size_bytes=3,last_modified='123',status='Ready')]
        self.db = Mock(); self.db.get_value.return_value = 'R1'
        self.db.sql.side_effect = lambda query,*a,**kw: self.rows if 'tabTeaching Resource File' in query else []
        fake = SimpleNamespace(db=self.db, get_all=Mock(side_effect=lambda *a, **kw:self.rows),
            get_doc=Mock(side_effect=lambda *a, **kw:self.doc), PermissionError=Denied,
            throw=lambda message, *args: (_ for _ in ()).throw(Denied(message)))
        self.fake = fake
        for patcher in (patch.object(resources, 'frappe', fake), patch.object(submissions, 'frappe', fake),
            patch.object(resources, 'teacher_name', return_value='TEACHER'),
            patch.object(resources, 'lock_resource', return_value=self.doc), patch.object(resources, 'audit'),
            patch.object(submissions, 'now_datetime', return_value='2026-11-25 10:00:00')):
            patcher.start(); self.addCleanup(patcher.stop)

    def start_data(self):
        return dict(request_id=self.doc.submission_request_id,title='Lesson',summary='Description',files=self.files)

    def test_start_retry_returns_same_resource(self):
        for _ in range(2):
            result = submissions.manage('start', self.start_data())
            self.assertEqual(result['name'], 'R1')
            self.assertNotIn('admin_note', result)
        self.doc.insert.assert_not_called()
        self.db.sql.assert_called_with('SELECT name FROM `tabTeacher` WHERE name=%s FOR UPDATE', ('TEACHER',))
        self.assertTrue(self.db.get_value.call_args.kwargs['for_update'])

    def test_new_submission_stamps_teacher_and_draft_on_server(self):
        self.db.get_value.return_value = None
        submissions.manage('start', self.start_data())
        data = self.fake.get_doc.call_args.args[0]
        self.assertEqual(data['uploaded_by_teacher'], 'TEACHER')
        self.assertEqual(data['status'], 'Draft')
        self.assertNotIn('admin_note', data)
        self.doc.insert.assert_called_once()

    def test_missing_or_unsupported_files_cannot_start(self):
        for files in ([], [dict(filename='a.exe',size=3,last_modified='1')], self.files * 2):
            with self.subTest(files=files), self.assertRaises(Denied):
                submissions.manage('start', {**self.start_data(), 'files': files})
        self.doc.save.assert_not_called()

    def test_unknown_actions_and_privileged_fields_are_denied(self):
        for action, data in [('publish', {}), ('save', {}), ('start', {**self.start_data(),'admin_note':'bad'}),
            ('start', {**self.start_data(),'uploaded_by_teacher':'OTHER'}), ('submit', {'resource':'R1','tags':['bad']})]:
            with self.subTest(action=action), self.assertRaises(Denied): submissions.manage(action,data)
        self.doc.save.assert_not_called()

    def test_other_teacher_cannot_read_start_or_submit(self):
        self.doc.uploaded_by_teacher = 'OTHER'
        for action, data in [('resume',{'resource':'R1'}),('submit',{'resource':'R1'}),('start',self.start_data())]:
            with self.subTest(action=action), self.assertRaises(Denied): submissions.manage(action,data)
        self.doc.save.assert_not_called()

    def test_start_cannot_change_original_manifest(self):
        with self.assertRaises(Denied): submissions.manage('start',{**self.start_data(),'files':[dict(filename='other.mp4',size=3,last_modified='123')]})
        self.doc.save.assert_not_called()

    def test_submit_complete_resource_once_and_keep_draft(self):
        result = submissions.manage('submit', {'resource':'R1'})
        first = self.doc.submitted_at
        self.assertTrue(result['submitted']); self.assertEqual(self.doc.status,'Draft')
        submissions.manage('submit', {'resource':'R1'})
        self.assertEqual(self.doc.submitted_at, first)
        self.doc.save.assert_called_once()
        self.assertNotIn('admin_note', result)

    def test_missing_incomplete_changed_or_extra_file_prevents_submission(self):
        original = self.rows[0].copy()
        cases = [[], [frappe._dict(original,status='Uploading')], [frappe._dict(original,size_bytes=2)],
            [frappe._dict(original,last_modified='wrong')], [frappe._dict(original),frappe._dict(original,name='F2')]]
        for rows in cases:
            self.rows = rows
            with self.subTest(rows=rows), self.assertRaises(Denied): submissions.manage('submit',{'resource':'R1'})
        self.doc.save.assert_not_called(); self.assertIsNone(self.doc.submitted_at)

    def test_submitted_or_archived_resource_cannot_upload(self):
        for status, submitted in [('Draft','2026-11-25'), ('Published',None), ('Archived',None)]:
            self.doc.status = status; self.doc.submitted_at = submitted
            with self.subTest(status=status), self.assertRaises(Denied):
                resources.require_upload_resource(self.doc, 'TEACHER')

    def test_file_signing_completion_and_cancel_check_owner(self):
        self.doc.uploaded_by_teacher = 'OTHER'
        for action in ('upload_state','complete_upload','cancel_upload'):
            with self.subTest(action=action), patch.object(resources.storage,'part_url') as sign, self.assertRaises(Denied):
                submissions.manage(action, {'file':'F1'})
            sign.assert_not_called()

    def test_init_only_accepts_original_files_and_rejects_replacements(self):
        with patch.object(resources,'init_upload') as upload:
            with self.assertRaises(Denied): submissions.manage('init_upload',dict(resource='R1',filename='other.mp4',size=3,last_modified='123'))
            upload.assert_not_called()
        with self.assertRaises(Denied):
            resources.init_upload(dict(resource='R1',filename='lesson.mp4',size=3,last_modified='123',request_id=self.doc.submission_request_id,replaces='OLD'),teacher='TEACHER')

    def test_file_request_id_is_stable_across_browser_retries(self):
        data = dict(resource='R1', filename='lesson.mp4',size=3,last_modified='123',request_id='browser-id')
        with patch.object(resources,'init_upload',return_value={}) as upload:
            submissions.manage('init_upload', data.copy()); submissions.manage('init_upload',{**data,'request_id':'different-browser-id'})
            self.assertEqual(upload.call_args_list[0].args[0]['request_id'],upload.call_args_list[1].args[0]['request_id'])
            self.assertEqual(upload.call_args.kwargs, {'teacher':'TEACHER'})

    def test_teacher_detail_and_upload_completion_do_not_expose_admin_note(self):
        self.fake.get_all.return_value = []; self.fake.get_all.side_effect = None; self.db.sql.return_value=[]; self.db.sql.side_effect=None
        with patch.object(resources,'require_user'), patch.object(resources,'teacher_access',return_value=([],900)):
            result = resources.detail('R1')
        self.assertNotIn('admin_note', result)
        self.assertEqual(resources.upload_result(self.doc,'TEACHER'), {'name':'R1','status':'Draft'})

    def test_admin_metadata_save_keeps_source_and_private_note(self):
        self.doc.modified = 'v1'; self.fake.get_all.return_value=[]; self.fake.get_all.side_effect=None
        with patch.object(resources,'require_user'),patch.object(resources,'detail',return_value={}):
            resources.save(dict(name='R1',modified='v1',title='Updated',summary='',admin_note='Reviewed',uploaded_by_teacher='OTHER',submitted_at='fake'))
        self.assertEqual(self.doc.admin_note,'Reviewed')
        self.assertEqual(self.doc.uploaded_by_teacher,'TEACHER'); self.assertIsNone(self.doc.submitted_at)

    def test_admin_cannot_publish_unsubmitted_teacher_resource(self):
        with patch.object(resources,'require_user'), self.assertRaises(Denied): resources.lifecycle('publish','R1','v1')
        self.doc.save.assert_not_called()


    def test_teacher_ppt_completion_queues_preview_without_returning_admin_detail(self):
        file = SimpleNamespace(name='F1', filename='lesson.pptx', kind='ppt',status='Uploading',
            upload_id='U1',object_key='private',size_bytes=3,mime='application/vnd.openxmlformats-officedocument.presentationml.presentation',replaces='',save=Mock())
        with patch.object(resources,'file_lock',return_value=(self.doc,file)), \
             patch.object(resources.storage,'parts',return_value=[{'PartNumber':1,'Size':3,'ETag':'etag'}]), \
             patch.object(resources.storage,'finish'), \
             patch.object(resources.storage,'head',return_value={'ContentLength':3,'ContentType':file.mime,'Metadata':{'qas-file':'F1'}}), \
             patch('qas_custom.services.teaching_resource_previews.queue') as preview, \
             patch.object(resources,'detail') as detail:
            result = resources.complete_upload('F1',teacher='TEACHER')
        self.assertEqual(result,{'name':'R1','status':'Draft'})
        preview.assert_called_once_with(file)
        detail.assert_not_called()
