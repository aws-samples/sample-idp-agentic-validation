<!-- SPDX-License-Identifier: Apache-2.0 -->
# Rollback of samples and fingerprints

The samples bucket is versioned. A commit deletes invalid samples and rewrites
`fingerprints/{typeId}.json`; both can be restored from a previous object version.
The commands below are for the operator to run with their own profile (they are not run by
the project). Replace `BUCKET`, `TYPE_ID`, `KEY` and `VERSION_ID`.

## 1. Find the version to restore (read only)

```bash
aws s3api list-object-versions --bucket BUCKET --prefix "samples/TYPE_ID/"
aws s3api list-object-versions --bucket BUCKET --prefix "fingerprints/TYPE_ID.json"
```

A sample deleted by a commit shows a delete marker; the previous version is the file to restore.

## 2. Restore the version

Copying a version onto the same key makes it the current one:

```bash
aws s3api copy-object --bucket BUCKET --key "KEY" \
  --copy-source "BUCKET/KEY?versionId=VERSION_ID"
```

Do it for the sample (`samples/TYPE_ID/<KIND>/<name>.pdf`) and, if needed, for
`fingerprints/TYPE_ID.json`. If the deletion was a delete marker, you can also remove the marker
with `aws s3api delete-object --bucket BUCKET --key "KEY" --version-id MARKER_VERSION_ID`.

## 3. Commit again

Run `POST /admin/document-types/{typeId}/samples/commit` from the portal. It regenerates the
fingerprints and the Knowledge Base metadata and starts an ingestion. If the restored file is
invalid, the commit deletes it again and reports the code in `failures`.
