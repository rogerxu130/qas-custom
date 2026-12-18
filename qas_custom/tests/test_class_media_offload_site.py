"""Site tests for moving classroom media to IDrive, with fictional files and an in-memory object store."""
import base64
import hashlib
import io
import re
import shutil
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_to_date, now_datetime
from frappe.utils.file_manager import save_file

from qas_custom.services import class_media_offload as offload
from qas_custom.services import class_media_storage as storage
from qas_custom.services import parent_feed, school_admin, teacher_portal, term_media

OBJECT = storage.OBJECT
# Far in the future, so a run can never pick up real media on the test site.
START, BEFORE, AFTER = "2099-01-01", "2098-12-31 23:59:59", "2099-01-01 00:00:00"


class FakeS3:
    def __init__(self):
        self.objects, self.fail, self.reads = {}, False, 0

    def _check(self):
        if self.fail:
            raise RuntimeError("https://secret-signed-url.example")

    def put_object(self, Bucket, Key, Body, ContentLength, ContentType, ContentMD5, Metadata):
        self._check()
        data = Body.read()
        assert len(data) == ContentLength
        assert base64.b64encode(hashlib.md5(data).digest()).decode() == ContentMD5
        self.objects[Key] = [data, Metadata]

    def head_object(self, Bucket, Key):
        self._check()
        data, metadata = self.objects[Key]
        return {"ContentLength": len(data), "Metadata": metadata}

    def get_object(self, Bucket, Key):
        self._check()
        self.reads += 1
        return {"Body": io.BytesIO(self.objects[Key][0])}

    def delete_object(self, Bucket, Key):
        self._check()
        self.objects.pop(Key, None)


# These DocTypes were created directly on the production site, so the app does not ship them.
PHOTO_DOCTYPES = {
    "Session Photo Item": dict(istable=1, fields=[("image", "Attach Image", None)]),
    "Session Photo Post": dict(fields=[
        ("course_session", "Link", "Course Sessions"), ("title", "Data", None), ("caption", "Small Text", None),
        ("status", "Select", "Draft\nPublished"), ("posted_at", "Datetime", None), ("teacher", "Link", "Teacher"),
        ("photos", "Table", "Session Photo Item")]),
}


class TestClassMediaOffload(FrappeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.created_doctypes = []
        for name, spec in PHOTO_DOCTYPES.items():
            if frappe.db.table_exists(name, cached=False):
                continue
            frappe.get_doc(dict(doctype="DocType", name=name, module="QAS Custom", custom=1, istable=spec.get("istable", 0),
                                fields=[dict(fieldname=f, fieldtype=t, label=f, options=o) for f, t, o in spec["fields"]],
                                permissions=[] if spec.get("istable") else [dict(role="System Manager", read=1)])).insert()
            cls.created_doctypes.insert(0, name)
        frappe.db.commit()

    @classmethod
    def tearDownClass(cls):
        frappe.db.rollback()
        for name in cls.created_doctypes:
            frappe.delete_doc("DocType", name, force=True)
            frappe.db.sql_ddl(f"DROP TABLE IF EXISTS `tab{name}`")
        frappe.db.commit()
        frappe.clear_cache()
        super().tearDownClass()

    def setUp(self):
        for doctype in (OBJECT, "Session Photo Post", "Session Photo Item", "Session Video Post"):
            if not frappe.db.table_exists(doctype):
                raise unittest.SkipTest(f"{doctype} is not installed on this site")
        self.s3, self.paths = FakeS3(), set()
        self.prefix = "CMTEST-" + uuid.uuid4().hex[:8]
        self.conf = {"class_media_access_key": "test", "class_media_secret_key": "test", "class_media_mode": None}
        # Jobs commit per file; keep every fixture inside the test transaction instead.
        for patcher in (patch.object(frappe.db, "commit"), patch.object(frappe.db, "rollback"),
                        patch.object(storage, "client", lambda: (self.s3, "bucket")),
                        patch.dict(frappe.local.conf, self.conf), patch.object(offload, "START_DATE", START), patch.object(frappe, "enqueue")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._remove_files)
        frappe.set_user("Administrator")
        self.term = self.insert("Term", self.prefix, term_name=self.prefix, start_date="2025-01-01", end_date="2025-02-01", status="Archived")
        self.slot = self.insert("Weekly Timeslot", self.prefix + "-W", term=self.prefix, day_of_week="Saturday", start_time="09:00:00", status="Inactive")
        self.session = self.insert("Course Sessions", self.prefix + "-S", weekly_timeslot=self.slot, session_date="2025-01-03", status="Completed")

    def _remove_files(self):
        for path in self.paths:
            path.unlink(missing_ok=True)

    def insert(self, doctype, name, **fields):
        frappe.get_doc(dict(doctype=doctype, name=name, **fields)).db_insert()
        return name

    def file(self, filename, content, doctype, name):
        file = save_file(filename, content, doctype, name, is_private=1)
        path = Path(file.get_full_path()).resolve()
        # save_file can leave a second copy without the content-hash suffix.
        self.paths |= {path, self.twin(path)}
        return file

    @staticmethod
    def twin(path):
        return path.with_name(path.stem[:-6] + path.suffix)

    def photo(self, tag="P", content=None, filename=None, status="Published", uploaded=AFTER):
        content = content or b"\xffphoto " + uuid.uuid4().bytes
        post = self.insert("Session Photo Post", f"{self.prefix}-{tag}", course_session=self.session, title="Test", status=status, creation=uploaded,
                           posted_at=now_datetime())
        file = self.file(filename or f"{self.prefix}-{tag}.png", content, "Session Photo Post", post)
        self.insert("Session Photo Item", f"{self.prefix}-{tag}-I", parent=post, parenttype="Session Photo Post", parentfield="photos", idx=1, image=file.file_url)
        return SimpleNamespace(post=post, file=file, url=file.file_url, content=content, path=Path(file.get_full_path()))

    def video(self, content=None):
        content = content or b"\xffvideo " + uuid.uuid4().bytes
        post = self.insert("Session Video Post", self.prefix + "-V", course_session=self.session, title="Test", status="Published", creation=AFTER,
                           posted_at=now_datetime())
        file = self.file(self.prefix + ".mp4", content, "Session Video Post", post)
        frappe.db.set_value("Session Video Post", post, "video", file.file_url)
        return SimpleNamespace(post=post, file=file, url=file.file_url, content=content, path=Path(file.get_full_path()))

    def row(self, media):
        return storage.get_object(media.url)

    def age_arm(self):
        frappe.db.sql(f"UPDATE `tab{OBJECT}` SET armed_at=%s WHERE armed_at IS NOT NULL", (add_to_date(now_datetime(), hours=-2),))

    def move(self):
        offload.run(); offload.run(); self.age_arm(); offload.run()

    def read(self, media):
        return storage.read_media(frappe.get_doc("File", media.file.name))

    def test_copy_then_release_keeps_media_readable(self):
        photo, video = self.photo(), self.video()
        modified = frappe.db.get_value("File", photo.file.name, "modified")
        offload.run()
        self.assertEqual(self.row(photo).status, "Copied")
        self.assertEqual(photo.path.read_bytes(), photo.content)
        offload.run()
        self.assertEqual(photo.path.read_bytes(), photo.content, "files must wait after being scheduled for release")
        offload.run()
        self.assertEqual(photo.path.read_bytes(), photo.content)
        self.age_arm()
        offload.run()
        for media in (photo, video):
            self.assertEqual((self.row(media).status, self.row(media).local_cleared), ("Offloaded", 1))
            self.assertEqual(media.path.stat().st_size, 0)
            self.assertEqual(self.read(media), media.content)
        self.assertEqual(frappe.db.get_value("File", photo.file.name, "modified"), modified)
        self.assertNotIn("CMTEST", "".join(self.s3.objects))

    def test_release_removes_only_the_unreferenced_extra_copy(self):
        photo, linked, changed = self.photo("A"), self.photo("B"), self.photo("C")
        twins = [self.twin(media.path) for media in (photo, linked, changed)]
        for twin, media in zip(twins, (photo, linked, changed)):
            twin.write_bytes(media.content)
        twins[2].write_bytes(b"a different file")
        self.insert("File", self.prefix + "-REF", file_name=twins[1].name, file_url=f"/private/files/{twins[1].name}", is_private=1)
        self.move()
        self.assertEqual([self.row(media).local_cleared for media in (photo, linked, changed)], [1, 1, 1])
        self.assertFalse(twins[0].exists())
        self.assertEqual(twins[1].read_bytes(), linked.content)
        self.assertEqual(twins[2].read_bytes(), b"a different file")
        self.assertEqual(self.read(photo), photo.content)

    def test_every_reader_returns_moved_media(self):
        photo, video = self.photo(), self.video()
        self.move()
        self.assertEqual(parent_feed._authorized_media(photo.url)["content"], photo.content)
        self.assertEqual(school_admin._get_school_admin_file_content(video.url)["content"], video.content)
        with patch.object(teacher_portal, "_require_teacher", return_value=SimpleNamespace(name="T")), patch.object(teacher_portal, "_get_owned_session"):
            self.assertEqual(teacher_portal.get_teacher_photo_content_data(photo.post, 1)["content"], photo.content)
            self.assertEqual(teacher_portal.get_teacher_video_content_data(video.post)["content"], video.content)

    def test_parent_authorization_runs_before_storage(self):
        photo = self.photo()
        self.move()
        with patch.object(parent_feed, "_require_parent", return_value="P"), \
                patch.object(parent_feed, "_validate_parent_session_access", side_effect=frappe.PermissionError):
            with self.assertRaises(frappe.PermissionError):
                parent_feed.get_parent_feed_photo_content(photo.post, 1)
        self.assertEqual(self.s3.reads, 0)

    def test_only_published_media_uploaded_since_the_start_date_moves(self):
        first, before = self.photo("FIRST"), self.photo("BEFORE", uploaded=BEFORE)
        draft = self.photo("DRAFT", status="Draft")
        for conf in ({"class_media_mode": "off"}, {"class_media_mode": "typo"}, {"class_media_mode": False}, {"class_media_secret_key": ""}):
            with patch.dict(frappe.local.conf, conf):
                offload.run()
            self.assertIsNone(self.row(first), conf)
        self.move()
        self.assertEqual(self.row(first).status, "Offloaded")
        for media in (before, draft):
            self.assertIsNone(self.row(media))
            self.assertEqual(media.path.read_bytes(), media.content)

    def test_off_mode_still_reads_moved_media(self):
        photo = self.photo()
        self.move()
        with patch.dict(frappe.local.conf, {"class_media_mode": "off"}):
            offload.run()
            self.assertEqual(self.read(photo), photo.content)

    def test_same_filename_never_reuses_a_moved_url(self):
        first = self.photo("A", filename=self.prefix + "-IMG.png")
        self.move()
        second = self.photo("B", filename=self.prefix + "-IMG.png")
        self.assertNotEqual(first.url, second.url)
        self.assertEqual(self.read(first), first.content)
        self.assertEqual(self.read(second), second.content)

    def test_identical_upload_after_move_gets_its_own_bytes(self):
        first = self.photo("A")
        self.move()
        second = self.file(self.prefix + "-copy.png", first.content, None, None)
        self.assertNotEqual(first.url, second.file_url)
        self.assertEqual(second.get_content(), first.content)

    def test_shared_file_stays_local(self):
        first = self.photo("A")
        second = self.photo("B", content=first.content)
        self.assertEqual(first.url, second.url)
        self.move()
        self.assertEqual((self.row(first).status, self.row(first).error), ("Skipped", "shared_file"))
        self.assertEqual(first.path.read_bytes(), first.content)

    def test_file_shared_after_copy_is_not_released(self):
        first = self.photo("A")
        offload.run()
        self.photo("B", content=first.content)
        offload.run(); self.age_arm(); offload.run()
        self.assertEqual(self.row(first).status, "Skipped")
        self.assertEqual(first.path.read_bytes(), first.content)
        self.assertTrue(frappe.db.get_value("File", first.file.name, "content_hash"))

    def test_failures_never_empty_the_local_file(self):
        photo = self.photo()
        self.s3.fail = True
        offload.run()
        row = self.row(photo)
        self.assertEqual((row.status, row.attempts, row.error), ("Failed", 1, "storage_request_failed"))
        self.s3.fail = False
        offload.run()
        self.assertEqual(self.row(photo).status, "Copied")
        offload.run(); self.age_arm()
        self.s3.objects[self.row(photo).object_key][0] = b"corrupt"
        offload.run()
        self.assertEqual(photo.path.read_bytes(), photo.content)
        offload.run(); self.age_arm(); offload.run()
        self.assertEqual(self.read(photo), photo.content)

    def test_changed_local_file_is_not_released(self):
        photo = self.photo()
        offload.run(); offload.run(); self.age_arm()
        photo.path.write_bytes(b"changed")
        offload.run()
        self.assertEqual(self.row(photo).error, "file_changed")
        self.assertEqual(photo.path.read_bytes(), b"changed")

    def test_interrupted_clear_is_finished_later(self):
        photo = self.photo()
        offload.run(); offload.run(); self.age_arm()
        with patch.object(offload, "_clear_one", side_effect=RuntimeError):
            offload.run()
        self.assertEqual(photo.path.read_bytes(), photo.content)
        self.assertEqual(self.read(photo), photo.content)
        offload.run()
        self.assertEqual(photo.path.stat().st_size, 0)

    def test_outage_and_corruption_are_reported_as_temporary(self):
        photo = self.photo()
        self.move()
        self.s3.fail = True
        with patch.object(frappe, "log_error") as log, self.assertRaises(storage.MediaUnavailableError):
            self.read(photo)
        self.assertNotIn("secret-signed-url", str(log.call_args))
        self.s3.fail = False
        self.s3.objects[self.row(photo).object_key][0] = b"x" * len(photo.content)
        with patch.object(frappe, "log_error"), self.assertRaises(storage.MediaUnavailableError):
            self.read(photo)

    def test_nothing_is_deleted_without_an_administrator(self):
        photo = self.photo()
        self.move()
        with patch.object(self.s3, "delete_object", side_effect=AssertionError("automatic deletion")):
            for _ in range(3):
                offload.run()
        self.assertEqual(self.read(photo), photo.content)

    def test_deleting_the_file_removes_the_stored_object(self):
        photo = self.photo()
        self.move()
        frappe.db.set_value("Session Photo Item", {"parent": photo.post}, "image", None)
        frappe.delete_doc("File", photo.file.name, ignore_permissions=True)
        self.assertEqual(self.row(photo).status, "Deleting")
        self.assertTrue(self.s3.objects)
        with patch.dict(frappe.local.conf, {"class_media_mode": "off"}):
            offload.run()
        self.assertFalse(self.s3.objects)
        self.assertIsNone(self.row(photo))

    def test_restore_returns_files_to_frappe(self):
        photo = self.photo()
        original_hash = frappe.db.get_value("File", photo.file.name, "content_hash")
        self.move()
        with patch.dict(frappe.local.conf, {"class_media_mode": "restore"}):
            offload.run()
        self.assertEqual(photo.path.read_bytes(), photo.content)
        self.assertEqual(self.row(photo).status, "Copied")
        self.assertEqual(frappe.db.get_value("File", photo.file.name, "content_hash"), original_hash)

    def archive(self):
        # Local sites can lack production's homework columns, and homework is irrelevant here.
        original = term_media._all
        with patch.object(term_media, "_all", lambda doctype, *args: [] if doctype == "Session Homework" else original(doctype, *args)):
            archive = term_media.start_archive(self.prefix)["name"]
        self.addCleanup(shutil.rmtree, term_media._directory(archive), True)
        return archive

    def test_archive_and_manual_cleanup_of_moved_media(self):
        photo, video = self.photo(), self.video()
        self.move()
        archive = self.archive()
        with patch.object(offload, "_copy_new") as copy, patch.object(offload, "_release_one", wraps=offload._release_one):
            offload.run()
            copy.assert_not_called()
        term_media.build_archive(archive)
        state = term_media.get_archive(archive)
        self.assertEqual((state["status"], state["summary"]), ("Completed", {"exported": 2, "failed": 0}))
        with ZipFile(term_media.download_path(archive, 1)) as bundle:
            files = [bundle.read(name) for name in bundle.namelist() if name.endswith((".png", ".mp4"))]
        self.assertCountEqual(files, [photo.content, video.content])
        self.assertFalse((term_media._directory(archive) / "source.tmp").exists())
        term_media.confirm_backup(archive)
        reads = self.s3.reads
        term_media.start_cleanup(archive, confirmation=self.prefix)
        term_media.clean_archive(archive)
        self.assertEqual(term_media.get_archive(archive)["cleanup_status"], "Completed")
        self.assertEqual(self.s3.reads, reads, "cleanup must not download files again")
        offload.run()
        self.assertFalse(self.s3.objects)

    def test_cleanup_of_copied_media_removes_both_copies(self):
        photo = self.photo()
        offload.run(); offload.run()
        archive = self.archive()
        term_media.build_archive(archive)
        term_media.confirm_backup(archive)
        term_media.start_cleanup(archive, confirmation=self.prefix)
        term_media.clean_archive(archive)
        self.assertEqual(term_media.get_archive(archive)["cleanup_status"], "Completed")
        offload.run()
        self.assertFalse(self.s3.objects)
        self.assertFalse(photo.path.exists() and photo.path.stat().st_size)

    def test_archive_reports_an_outage_per_file(self):
        self.photo()
        self.move()
        archive = self.archive()
        self.s3.fail = True
        term_media.build_archive(archive)
        self.assertEqual(term_media.get_archive(archive)["status"], "Partial")

    def test_busy_term_is_left_alone(self):
        photo = self.photo()
        self.archive()
        offload.run()
        self.assertIsNone(self.row(photo))


class TestClassMediaConfiguration(unittest.TestCase):
    KEYS = dict(class_media_access_key="test", class_media_secret_key="test")
    PLACE = dict(ENDPOINT="https://x.idrivee2.com", REGION="r", BUCKET="b")

    def client(self, keys=None, **place):
        with patch.object(storage.frappe.local, "conf", frappe._dict(self.KEYS if keys is None else keys)), \
                patch.multiple(storage, **{**self.PLACE, **place}):
            return storage.client()

    def test_endpoint_is_restricted_and_complete(self):
        for place in ({"ENDPOINT": "http://x.idrivee2.com"}, {"ENDPOINT": "https://example.com"},
                      {"ENDPOINT": "https://x.idrivee2.com/bucket"}, {"ENDPOINT": ""}, {"REGION": ""}):
            with self.assertRaises(storage.MediaStorageError):
                self.client(**place)
        with self.assertRaises(storage.MediaStorageError):
            self.client(keys={})
        self.assertEqual(self.client()[1], "b")

    def test_two_keys_are_enough_to_start(self):
        for conf, mode in (({}, "off"), ({"class_media_mode": "restore"}, "off"), (self.KEYS, "on"),
                           ({**self.KEYS, "class_media_mode": "off"}, "off"), ({**self.KEYS, "class_media_mode": "restore"}, "restore")):
            with patch.object(storage.frappe.local, "conf", frappe._dict(conf)):
                self.assertEqual(offload.current_mode(), mode)

    def test_bucket_location_is_set_in_code(self):
        with patch.object(storage.frappe.local, "conf", frappe._dict(self.KEYS)):
            self.assertEqual(storage.client()[1], "qas-student-artworks")
        self.assertEqual(offload.START_DATE, "2026-12-19")

    def test_hourly_run_keeps_the_other_hourly_jobs(self):
        from qas_custom import hooks

        jobs = hooks.scheduler_events["cron"]["0 * * * *"]
        for job in ("class_media_offload.enqueue_run", "admin_followups.scheduled_digest", "send_teacher_next_day_schedule_reminders"):
            self.assertTrue(any(name.endswith(job) for name in jobs), job)

    def test_classroom_readers_use_the_shared_reader(self):
        services = Path(storage.__file__).parent
        for name in ("parent_feed.py", "teacher_portal.py", "school_admin.py", "campus_admin.py", "school_admin_reporting.py"):
            self.assertIsNone(re.search(r"\.get_content\(\)", (services / name).read_text()), f"{name} bypasses read_media")
