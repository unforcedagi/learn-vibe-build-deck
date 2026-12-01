"""Put each student's showcase recording on their account page (private R2 bucket lvb-gift-videos).

    python3 tools/publish_showcase_videos.py MAP.json --day 2026-11-30          # dry run
    uv run -q --no-project --with boto3 python3 tools/publish_showcase_videos.py MAP.json --day 2026-11-30 --go

MAP.json is {"<students.id>": "/abs/path/to/video.mp4", ...}: one recording per student, from one
showcase night. --day is that night; it must be a demo night in schedule/semester.json, and the
account page titles the video with it ("Your showcase · Nov 30"). The Worker serves
showcase/<id>.mp4 at /showcase-video/<id> only to that student's own session or an instructor
(worker/src/index.js, handleStudentVideo). Gift videos (gift/<id>.mp4) are never read or written.

Before anything is uploaded, every row must pass: the id is a real student in production D1 (read
through the course Worker's sync API with the admin key, worker/lvb_admin.py), not an instructor,
with a roster email; the file is an absolute path to a readable MP4; no file is mapped to two ids.
One failing row stops the whole run, and nothing is uploaded.

Safe to re-run: a video already stored with the same bytes (size and MD5) and the same day is
skipped; a changed one replaces the old object. --go needs a short-lived Cloudflare key in
CLOUDFLARE_API_TOKEN, given by a cf-job card (template r2-bucket-write on lvb-gift-videos); R2 is
reached over its S3 API with that key's S3 credentials (key id = token id, secret = SHA-256 of the
token). Without a key a dry run still checks the map but not the bucket.

Output names students by id only. No names, emails, paths or URLs are printed.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "worker"))

ACCOUNT_ID = "8f2a7eb9d5e21ffa902a76cf62975c82"  # Unforced Development
BUCKET = "lvb-gift-videos"
PREFIX = "showcase/"
MAX_BYTES = 5 * 1024 ** 3  # one S3 PUT
SEMESTER = ROOT / "schedule/semester.json"


def key_for(student_id):
    return f"{PREFIX}{int(student_id)}.mp4"


def showcase_days():
    """The demo nights (YYYY-MM-DD) from semester.json: the only valid --day values."""
    return sorted(m["date"] for m in json.loads(SEMESTER.read_text())["meetings"] if m.get("demo_signup"))


# ---------------------------------------------------------------------------- the map

def digests(path):
    md5, size = hashlib.md5(), 0
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            md5.update(chunk)
            size += len(chunk)
    return {"md5": md5.hexdigest(), "size": size}


def is_mp4(path):
    with open(path, "rb") as f:
        head = f.read(12)
    return len(head) == 12 and head[4:8] == b"ftyp"


def check_map(entries, students):
    """(rows, problems): rows are [(id, path)] when every entry is proven; problems {label: reason}.

    entries: the map's (key, value) pairs as written. students: production rows
    {id, email, is_instructor}. Reasons never quote a name, email or path."""
    by_id = {int(s["id"]): s for s in students}
    rows, problems, ids, files = [], {}, set(), {}
    for n, (raw_id, raw_path) in enumerate(entries, 1):
        if not re.fullmatch(r"\d{1,9}", str(raw_id)):
            problems[f"entry {n}"] = "the key is not a student id"
            continue
        sid = int(raw_id)
        label = f"s{sid}"
        if sid in ids:
            problems[label] = "the id appears twice"
            continue
        ids.add(sid)
        s = by_id.get(sid)
        if not s:
            problems[label] = "id not in production D1"
            continue
        if s.get("is_instructor"):
            problems[label] = "id is an instructor"
            continue
        if not (s.get("email") or "").strip():
            problems[label] = "no roster email"
            continue
        if not isinstance(raw_path, str) or not os.path.isabs(raw_path):
            problems[label] = "the path is not absolute"
            continue
        p = Path(raw_path)
        if not p.is_file():
            problems[label] = "file missing"
            continue
        real = p.resolve()
        if real in files:
            problems[label] = f"same file as s{files[real]}"
            continue
        files[real] = sid
        if p.suffix.lower() != ".mp4" or not is_mp4(p):
            problems[label] = "not an MP4 file"
            continue
        size = p.stat().st_size
        if size == 0 or size > MAX_BYTES:
            problems[label] = "empty or over 5 GiB"
            continue
        rows.append((sid, p))
    return rows, problems


def load_entries(path):
    """The map's pairs in file order, keeping duplicate keys (json.load would drop one)."""
    data = json.loads(Path(path).read_text(), object_pairs_hook=lambda pairs: pairs)
    if not isinstance(data, list) or not data:
        sys.exit("the map must be a non-empty JSON object {student_id: absolute path}")
    return data


# ---------------------------------------------------------------------------- production

def production_students():
    import lvb_admin  # the course Worker's sync API, admin key from ~/.config/lvb/admin.key
    try:
        return lvb_admin.rows("students")
    except lvb_admin.ApiError as e:
        sys.exit(f"could not read students from the Worker: {e}")


def r2_bucket():
    """A boto3 S3 client for R2 holding the cf-job key's S3 credentials, or None without a key."""
    token = os.environ.get("CLOUDFLARE_API_TOKEN")
    if not token:
        return None
    import boto3  # uv run --with boto3
    from botocore.config import Config
    req = urllib.request.Request("https://api.cloudflare.com/client/v4/user/tokens/verify",
                                 headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            token_id = json.load(res)["result"]["id"]
    except Exception as e:  # never echo the token or the reply body
        sys.exit(f"could not look up the key's id ({e.__class__.__name__}); is it a live cf-job key?")
    return boto3.client(
        "s3", endpoint_url=f"https://{ACCOUNT_ID}.r2.cloudflarestorage.com", region_name="auto",
        aws_access_key_id=token_id, aws_secret_access_key=hashlib.sha256(token.encode()).hexdigest(),
        # boto3 1.36+ adds CRC checksums R2 doesn't take on every call; Content-MD5 checks the bytes instead.
        config=Config(retries={"max_attempts": 3, "mode": "standard"},
                      request_checksum_calculation="when_required", response_checksum_validation="when_required"))


def stored(s3, bucket):
    """{key: {"size", "etag"}} for everything under showcase/."""
    out = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX):
        for o in page.get("Contents", []):
            out[o["Key"]] = {"size": int(o["Size"]), "etag": o["ETag"].strip('"')}
    return out


def stored_day(s3, bucket, key):
    return s3.head_object(Bucket=bucket, Key=key).get("Metadata", {}).get("day")


def put(s3, bucket, key, path, md5, day):
    import base64
    with open(path, "rb") as f:
        res = s3.put_object(Bucket=bucket, Key=key, Body=f, ContentType="video/mp4", Metadata={"day": day},
                            ContentMD5=base64.b64encode(bytes.fromhex(md5)).decode())
    return res["ETag"].strip('"')


# ---------------------------------------------------------------------------- main

def main(argv=None, students=None, s3=None, bucket=BUCKET):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("map", help='JSON file {"<student id>": "/abs/path.mp4", ...}')
    ap.add_argument("--day", required=True, help="the showcase night, YYYY-MM-DD (a demo night in semester.json)")
    ap.add_argument("--go", action="store_true", help="upload (default is a dry run)")
    a = ap.parse_args(argv)

    days = showcase_days()
    if a.day not in days:
        sys.exit(f"--day must be one of the demo nights: {', '.join(days)}")
    entries = load_entries(a.map)
    rows, problems = check_map(entries, production_students() if students is None else students)
    print(f"map rows: {len(entries)}; proven: {len(rows)}; refused: {len(problems)}")
    for label, why in problems.items():
        print(f"  refused {label}: {why}")
    if problems:
        print("nothing uploaded: fix the map and run again")
        return 1

    s3 = s3 if s3 is not None else r2_bucket()
    if s3 is None:
        if a.go:
            sys.exit("no CLOUDFLARE_API_TOKEN in the environment: run --go under cf-job (r2-bucket-write on lvb-gift-videos)")
        print(f"dry run, bucket not checked (no key); would upload for {a.day}: " + ", ".join(f"s{s}" for s, _ in rows))
        return 0

    have = stored(s3, bucket)
    todo, current = [], []
    for sid, path in rows:
        d = digests(path)
        h = have.get(key_for(sid))
        same = h and h["size"] == d["size"] and h["etag"] == d["md5"] and stored_day(s3, bucket, key_for(sid)) == a.day
        (current if same else todo).append((sid, path, d, "replace" if h else "new"))
    print(f"already stored with the same bytes and day: {len(current)}; to upload: {len(todo)} "
          f"({sum(t[2]['size'] for t in todo) / 1e6:.0f} MB)")
    if not a.go:
        print("dry run; pass --go to upload: " + (", ".join(f"s{s} ({why})" for s, _, _, why in todo) or "nothing"))
        return 0

    for sid, path, d, why in todo:
        etag = put(s3, bucket, key_for(sid), path, d["md5"], a.day)
        if etag != d["md5"]:
            sys.exit(f"s{sid}: stored object does not match the local file (md5)")
        print(f"  uploaded s{sid} ({why}, {d['size'] / 1e6:.1f} MB, md5 ok)")

    have = stored(s3, bucket)
    good = [sid for sid, _, d, _ in todo + current
            if have.get(key_for(sid), {}).get("size") == d["size"] and have[key_for(sid)]["etag"] == d["md5"]
            and stored_day(s3, bucket, key_for(sid)) == a.day]
    print(f"stored and matching (size, md5, day): {len(good)} of {len(rows)}")
    return 0 if len(good) == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
