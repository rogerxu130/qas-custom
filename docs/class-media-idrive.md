# Classroom media in IDrive e2

Published classroom photos and videos uploaded from 1 January 2027 move from Frappe to a private IDrive e2 bucket after 30 days. Anything uploaded earlier stays in Frappe. Portals are unchanged: every view still goes through the existing permission checks, and Frappe fetches the bytes. Media never expires; it is deleted only after an administrator deletes the File, normally through Term Media Archives.

Workshop media, homework attachments and `Course Sessions.photos` are not moved.

## Setup

Add two values to site config: `class_media_access_key` and `class_media_secret_key`. Moving starts once both are present. Never put them in code.

The rest is in code: `ENDPOINT`, `REGION` and `BUCKET` in `services/class_media_storage.py`; `START_DATE` and `RETAIN_DAYS` in `services/class_media_offload.py`. Once media has moved, do not change the storage location without moving the objects too.

For emergencies only, `class_media_mode` can be set to `off` (stop moving files) or `restore` (bring every file back). Leave it out otherwise. Keep both keys while any file is `Offloaded`, even when `off`, or moved media cannot be opened.

## How it runs

The job is queued hourly from 01:00 to 05:00 site time and works for up to 40 minutes. A file is copied, then scheduled for release, then emptied at least an hour later after its hash and the stored object are checked again. A new file therefore needs three runs. The emptied file stays as a 0-byte placeholder, so opening it from a Desk attachment link shows nothing; use a portal.

Frappe's `save_file` writes each upload twice and links only one copy. Emptying a file also deletes that extra copy, but only when it is byte-identical and nothing refers to it.

Progress is in the read-only `Class Media Object` list (System Manager): `Copying`, `Copied`, `Offloaded`, `Failed`, `Skipped`, `Deleting`. `Failed` is retried on later runs, up to five attempts. `Skipped` files stay in Frappe; `shared_file` means another record uses the same file. Terms with a running archive or cleanup are left alone.

## Rollout and rollback

1. Deploy and migrate, then add the two keys.
2. The first files move on 31 January 2027 at the earliest. Afterwards, review `Failed` and `Skipped`, and open a moved photo and video as a parent, teacher and admin.

To undo, set `class_media_mode` to `restore` and wait until no row is `Offloaded` **before** deploying older code. Older code would show moved media as empty files.
