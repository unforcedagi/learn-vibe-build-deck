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
with a roster email; the file is an absolute path to a readable MP4 under 4 GiB; no recording (by
MD5, whatever its file name) is mapped to two ids. One failing row stops the whole run, and nothing is
uploaded. Each run lists, by id, the showcase videos in the bucket that are not in its map.

A video put on the wrong account comes down with
    ... publish_showcase_videos.py --remove 7 [--remove 8] --go      (dry run without --go)

Safe to re-run: a video already stored with the same bytes (size and MD5) and the same day is
skipped; a changed one replaces the old object. --go needs a short-lived Cloudflare key in
CLOUDFLARE_API_TOKEN, given by a cf-job card (template r2-bucket-write on lvb-gift-videos); R2 is
reached over its S3 API with that key's S3 credentials (key id = token id, secret = SHA-256 of the
token). Without a key a dry run still checks the map but not the bucket.

Output names students by id only. No names, emails, paths or URLs are printed.
"""
import argparse
import base64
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
MAX_BYTES = 4 * 1024 ** 3  # one S3 PUT (R2 takes a little under 5 GiB); talks are ~100-250 MB
CF_API = "https://api.cloudflare.com/client/v4"
SEMESTER = ROOT / "schedule/semester.json"


def key_for(student_id):
    return f"{PREFIX}{int(student_id)}.mp4"


def id_of(key):
    m = re.fullmatch(r"showcase/([0-9]+)\.mp4", key)
    return int(m.group(1)) if m else None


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
    """(rows, problems): rows are [(id, path, digests)] when every entry is proven; problems {label: reason}.

    entries: the map's (key, value) pairs as written. students: production rows
    {id, email, is_instructor}. Reasons never quote a name, email or path."""
    by_id = {int(s["id"]): s for s in students}
    rows, problems, ids, videos = [], {}, set(), {}
    for n, (raw_id, raw_path) in enumerate(entries, 1):
        if not re.fullmatch(r"[0-9]{1,9}", str(raw_id)):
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
        # An OSError names the path, which may carry the student's name: say only the id.
        try:
            if p.suffix.lower() != ".mp4" or not is_mp4(p):
                problems[label] = "not an MP4 file"
                continue
            size = p.stat().st_size
            if size == 0 or size > MAX_BYTES:
                problems[label] = "empty or over 4 GiB"
                continue
            d = digests(p)
        except OSError as e:
            problems[label] = f"could not read the file ({e.__class__.__name__})"
            continue
        if d["md5"] in videos:  # the same recording (any name, copy or link) for two students
            problems[label] = f"same video as s{videos[d['md5']]}"
            continue
        videos[d["md5"]] = sid
        rows.append((sid, p, d))
    return rows, problems


def load_entries(path):
    """The map's pairs in file order, keeping duplicate keys (json.load would drop one)."""
    text = Path(path).read_text()
    data = json.loads(text, object_pairs_hook=lambda pairs: pairs)
    if not text.lstrip().startswith("{") or not data:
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
    account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", ACCOUNT_ID)
    if account != ACCOUNT_ID:
        sys.exit("the key is for another Cloudflare account; the course bucket is on Unforced Development")
    return boto3.client(
        "s3", endpoint_url=f"https://{ACCOUNT_ID}.r2.cloudflarestorage.com", region_name="auto",
        aws_access_key_id=token_id(token), aws_secret_access_key=hashlib.sha256(token.encode()).hexdigest(),
        # boto3 1.36+ adds CRC checksums R2 doesn't take on every call; Content-MD5 checks the bytes instead.
        config=Config(retries={"max_attempts": 3, "mode": "standard"},
                      request_checksum_calculation="when_required", response_checksum_validation="when_required"))


def token_id(token, api=CF_API):
    """The key's id, its S3 access key id. cf-job keys are account tokens; a user token verifies elsewhere."""
    for path in (f"/accounts/{ACCOUNT_ID}/tokens/verify", "/user/tokens/verify"):
        req = urllib.request.Request(api + path, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                tid = (json.load(res).get("result") or {}).get("id")
        except Exception:  # never echo the token or the reply body
            continue
        if tid:
            return tid
    sys.exit("could not look up the key's id (account and user token verify both refused); is it a live cf-job key?")


def stored(s3, bucket):
    """{key: {"size", "etag"}} for everything under showcase/."""
    out = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX):
        for o in page.get("Contents", []):
            out[o["Key"]] = {"size": int(o["Size"]), "etag": o["ETag"].strip('"')}
    return out


def stored_day(s3, bucket, key):
    return s3.head_object(Bucket=bucket, Key=key).get("Metadata", {}).get("day")


def put(s3, bucket, key, f, md5, day):
    res = s3.put_object(Bucket=bucket, Key=key, Body=f, ContentType="video/mp4", Metadata={"day": day},
                        ContentMD5=base64.b64encode(bytes.fromhex(md5)).decode())
    return res["ETag"].strip('"')


# ---------------------------------------------------------------------------- main

def main(argv=None, students=None, s3=None, bucket=BUCKET):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("map", nargs="?", help='JSON file {"<student id>": "/abs/path.mp4", ...}')
    ap.add_argument("--day", help="the showcase night, YYYY-MM-DD (a demo night in semester.json)")
    ap.add_argument("--remove", type=int, action="append", metavar="ID",
                    help="take down showcase/<ID>.mp4 (a video put on the wrong account); repeatable")
    ap.add_argument("--go", action="store_true", help="upload or remove (default is a dry run)")
    a = ap.parse_args(argv)
    if a.remove:
        if a.map:
            ap.error("--remove takes no map")
        return remove(a, s3, bucket)
    if not a.map or not a.day:
        ap.error("give a map and --day (or --remove ID)")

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
            sys.exit(NO_KEY)
        print(f"dry run, bucket not checked (no key); would upload for {a.day}: " + ", ".join(f"s{r[0]}" for r in rows))
        return 0

    have = stored(s3, bucket)
    todo, current = [], []
    for sid, path, d in rows:
        h = have.get(key_for(sid))
        same = h and h["size"] == d["size"] and h["etag"] == d["md5"] and stored_day(s3, bucket, key_for(sid)) == a.day
        (current if same else todo).append((sid, path, d, "replace" if h else "new"))
    others = sorted(i for i in map(id_of, have) if i is not None and i not in {r[0] for r in rows})
    if others:
        print("other showcase videos in the bucket, not in this map: " + ", ".join(f"s{i}" for i in others))
    print(f"already stored with the same bytes and day: {len(current)}; to upload: {len(todo)} "
          f"({sum(t[2]['size'] for t in todo) / 1e6:.0f} MB)")
    if not a.go:
        print("dry run; pass --go to upload: " + (", ".join(f"s{s} ({why})" for s, _, _, why in todo) or "nothing"))
        return 0

    from botocore.exceptions import BotoCoreError, ClientError  # boto3 is there whenever s3 is
    for sid, path, d, why in todo:
        # Errors name the id only: a path or a botocore message may carry the student's name.
        try:
            f = open(path, "rb")
        except OSError as e:  # the file moved since the check
            sys.exit(f"s{sid}: could not read the file ({e.__class__.__name__}); nothing more uploaded")
        try:
            with f:
                etag = put(s3, bucket, key_for(sid), f, d["md5"], a.day)
        except (BotoCoreError, ClientError, OSError) as e:  # BadDigest if the file changed, a dropped connection
            r = getattr(e, "response", None)
            code = (r.get("Error", {}).get("Code") if isinstance(r, dict) else None) or e.__class__.__name__
            sys.exit(f"s{sid}: upload refused or failed ({code}); nothing more uploaded, re-run to resume")
        except Exception as e:  # anything else: still no traceback that could print a path
            sys.exit(f"s{sid}: upload failed ({e.__class__.__name__}); nothing more uploaded")
        if etag != d["md5"]:  # never leave unchecked bytes on a student's page
            lost = " (their earlier video was already replaced)" if why == "replace" else ""
            try:
                s3.delete_object(Bucket=bucket, Key=key_for(sid))
            except Exception as e:
                sys.exit(f"s{sid}: stored object did not match the checked file (md5) and could not be removed "
                         f"({e.__class__.__name__}): take it down with --remove {sid} --go")
            sys.exit(f"s{sid}: stored object did not match the checked file (md5); removed it{lost}. "
                     "Nothing more uploaded; re-run to upload it again")
        print(f"  uploaded s{sid} ({why}, {d['size'] / 1e6:.1f} MB, md5 ok)")

    have = stored(s3, bucket)
    good = [sid for sid, _, d, _ in todo + current
            if have.get(key_for(sid), {}).get("size") == d["size"] and have[key_for(sid)]["etag"] == d["md5"]
            and stored_day(s3, bucket, key_for(sid)) == a.day]
    print(f"stored and matching (size, md5, day): {len(good)} of {len(rows)}")
    return 0 if len(good) == len(rows) else 1


NO_KEY = "no CLOUDFLARE_API_TOKEN in the environment: run --go under cf-job (r2-bucket-write on lvb-gift-videos)"


def remove(a, s3, bucket):
    """Take down showcase/<id>.mp4 for each --remove id. Only showcase/ keys; a gift is never touched."""
    keys = [key_for(i) for i in a.remove]
    s3 = s3 if s3 is not None else r2_bucket()
    if s3 is None:
        if a.go:
            sys.exit(NO_KEY)
        print("dry run, bucket not checked (no key); would remove: " + ", ".join(f"s{i}" for i in a.remove))
        return 0
    have = stored(s3, bucket)
    there = [k for k in keys if k in have]
    print("stored: " + (", ".join(f"s{id_of(k)}" for k in there) or "none of them"))
    if not a.go:
        print("dry run; pass --go to remove them")
        return 0
    for k in there:
        s3.delete_object(Bucket=bucket, Key=k)
    left = [k for k in keys if k in stored(s3, bucket)]
    print(f"removed {len(there) - len(left)}; still stored: " + (", ".join(f"s{id_of(k)}" for k in left) or "none"))
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
