# Classroom media in IDrive e2

Published classroom photos and videos older than the retention period move from Frappe to a private IDrive e2 bucket. Portals are unchanged: every view still goes through the existing permission checks, and Frappe fetches the bytes. Media never expires; it is deleted only after an administrator deletes the File, normally through Term Media Archives.

Workshop media, homework attachments and `Course Sessions.photos` are not moved.

## Site config

| Key | Meaning |
|---|---|
| `class_media_mode` | `off` (default), `copy`, `free` or `restore` |
| `class_media_retain_days` | Days kept in Frappe, default 30 |
| `class_media_terms` | Optional list of Term IDs, for a trial run |
| `class_media_endpoint` | HTTPS regional endpoint, without the bucket |
| `class_media_region`, `class_media_bucket` | Region and private bucket |
| `class_media_access_key`, `class_media_secret_key` | Separate key for this bucket |

Keep the storage settings while any file is `Offloaded`, in every mode including `off`.

## How it runs

The job is queued hourly from 01:00 to 05:00 site time and works for up to 40 minutes. In `free` mode a file is copied, then scheduled for release, then emptied at least an hour later after its hash and the stored object are checked again. A new file therefore needs three runs. The emptied file stays as a 0-byte placeholder, so opening it from a Desk attachment link shows nothing; use a portal.

Frappe's `save_file` writes each upload twice and links only one copy. Emptying a file also deletes that extra copy, but only when it is byte-identical and nothing refers to it.

Progress is in the read-only `Class Media Object` list (System Manager): `Copying`, `Copied`, `Offloaded`, `Failed`, `Skipped`, `Deleting`. `Failed` is retried on later runs, up to five attempts. `Skipped` files stay in Frappe; `shared_file` means another record uses the same file. Terms with a running archive or cleanup are left alone.

## Rollout and rollback

1. Deploy and migrate with `class_media_mode` unset.
2. Add the storage settings, set `class_media_terms` to one old Term, and use `copy`. Review `Failed` and `Skipped`.
3. Download that Term's archive, then use `free`. Check photos and a video as a parent, teacher and admin.
4. Remove `class_media_terms`.

To undo, set `restore` and wait until no row is `Offloaded` **before** deploying older code. Older code would show moved media as empty files.
