"""tools/publish_showcase_videos.py: a recording goes to a student id only when the id is a real,
non-instructor student and the file is a real MP4 mapped once; one bad row stops the run; the
upload lands under showcase/ with its day and never touches gift/. Invented data only; R2 is a
local S3 server (moto), so the boto3 calls are the real ones.

    uv run -q --no-project --with boto3 --with 'moto[s3,server]' \
        python3 -m unittest worker/test/test_publish_showcase_videos.py
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
import publish_showcase_videos as ps  # noqa: E402

STUDENTS = [
    {"id": 7, "name": "Ana Example", "email": "ana@example.invalid", "is_instructor": 0},
    {"id": 8, "name": "Bo Example", "email": "bo@example.invalid", "is_instructor": 0},
    {"id": 9, "name": "Teacher Example", "email": "teach@example.invalid", "is_instructor": 1},
    {"id": 10, "name": "Cy Example", "email": "", "is_instructor": 0},
]
DAY = "2026-11-30"


def mp4(path, filler=b"a"):
    Path(path).write_bytes(b"\x00\x00\x00\x18ftypisom" + filler * 2000)
    return str(path)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.a = mp4(self.dir / "talk-a.mp4", b"a")
        self.b = mp4(self.dir / "talk-b.mp4", b"b")
        self.copy = mp4(self.dir / "talk-a-copy.mp4", b"a")
        self.locked = mp4(self.dir / "talk-locked.mp4", b"l")
        os.chmod(self.locked, 0)

    def tearDown(self):
        self.tmp.cleanup()

    def write_map(self, text):
        p = self.dir / "map.json"
        p.write_text(text if isinstance(text, str) else json.dumps(text))
        return str(p)

    def run_main(self, args, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                code = ps.main(args, students=STUDENTS, **kw)
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()


class CheckMap(Base):
    def problems(self, entries):
        return ps.check_map(entries, STUDENTS)[1]

    def test_the_suffix_is_checked_before_any_read(self):
        notes = self.dir / "notes.txt"
        notes.write_text("x")
        os.chmod(notes, 0)
        self.assertEqual(self.problems([("7", str(notes))]), {"s7": "not an MP4 file"})

    @unittest.skipIf(os.geteuid() == 0, "root reads a mode-000 file")
    def test_an_unreadable_file_is_refused_without_its_path(self):
        problems = self.problems([("7", self.locked)])
        self.assertEqual(problems, {"s7": "could not read the file (PermissionError)"})

    def test_a_good_map_is_proven(self):
        rows, problems = ps.check_map([("7", self.a), ("8", self.b)], STUDENTS)
        self.assertEqual(problems, {})
        self.assertEqual([r[0] for r in rows], [7, 8])

    def test_each_bad_row_is_refused(self):
        text = self.dir / "notes.mp4"
        text.write_text("not a video at all")
        cases = {
            "unknown id": ([("99", self.a)], "s99"),
            "instructor": ([("9", self.a)], "s9"),
            "no roster email": ([("10", self.a)], "s10"),
            "not an id": ([("ana", self.a)], "entry 1"),
            "a non-ASCII digit": ([("\uff17", self.a)], "entry 1"),
            "relative path": ([("7", "talk-a.mp4")], "s7"),
            "missing file": ([("7", str(self.dir / "gone.mp4"))], "s7"),
            "not an mp4": ([("7", str(text))], "s7"),
            "id twice": ([("7", self.a), ("7", self.b)], "s7"),
            "one file for two students": ([("7", self.a), ("8", self.a)], "s8"),
            "a copy of one recording for two students": ([("7", self.a), ("8", self.copy)], "s8"),
        }
        for label, (entries, who) in cases.items():
            self.assertIn(who, self.problems(entries), label)


class DryRun(Base):
    def test_fixture_map_prints_ids_only(self):
        code, out = self.run_main([self.write_map({"7": self.a, "8": self.b}), "--day", DAY], s3=None)
        self.assertEqual(code, 0)
        self.assertIn("s7, s8", out)
        for secret in ("Ana", "Bo", "example.invalid", self.tmp.name, "talk-a", "http"):
            self.assertNotIn(secret, out)

    def test_an_unknown_id_stops_the_whole_run(self):
        code, out = self.run_main([self.write_map({"7": self.a, "99": self.b}), "--day", DAY, "--go"], s3=None)
        self.assertEqual(code, 1)
        self.assertIn("refused s99: id not in production D1", out)
        self.assertIn("nothing uploaded", out)

    def test_the_map_must_be_an_object(self):
        for text in ('[["7", "/x.mp4"]]', '["12"]', '[1, 2]', '{}'):
            code, _ = self.run_main([self.write_map(text), "--day", DAY], s3=None)
            self.assertIn("non-empty JSON object", str(code), text)

    def test_day_must_be_a_demo_night(self):
        code, _ = self.run_main([self.write_map({"7": self.a}), "--day", "2026-12-25"], s3=None)
        self.assertIn("demo nights", str(code))
        self.assertEqual(ps.showcase_days(), ["2026-11-30", "2026-12-04"])

    def test_go_without_a_key_refuses(self):
        os.environ.pop("CLOUDFLARE_API_TOKEN", None)
        code, _ = self.run_main([self.write_map({"7": self.a}), "--day", DAY, "--go"])
        self.assertIn("cf-job", str(code))


class Upload(Base):
    @classmethod
    def setUpClass(cls):
        import boto3
        from moto.server import ThreadedMotoServer
        cls.server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
        cls.server.start()
        host, port = cls.server.get_host_and_port()
        cls.s3 = boto3.client("s3", endpoint_url=f"http://{host}:{port}", region_name="us-east-1",
                              aws_access_key_id="test", aws_secret_access_key="test")

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def setUp(self):
        super().setUp()
        self.bucket = f"t-{os.urandom(4).hex()}"
        self.s3.create_bucket(Bucket=self.bucket)
        self.s3.put_object(Bucket=self.bucket, Key="gift/7.mp4", Body=b"the gift film")

    def go(self, mapping, day=DAY):
        return self.run_main([self.write_map(mapping), "--day", day, "--go"], s3=self.s3, bucket=self.bucket)

    def obj(self, key):
        o = self.s3.get_object(Bucket=self.bucket, Key=key)
        return o["Body"].read(), o["Metadata"].get("day"), o["ContentType"]

    def test_upload_skip_replace(self):
        code, out = self.go({"7": self.a, "8": self.b})
        self.assertEqual(code, 0, out)
        self.assertIn("stored and matching (size, md5, day): 2 of 2", out)
        self.assertEqual(self.obj("showcase/7.mp4"), (Path(self.a).read_bytes(), DAY, "video/mp4"))
        self.assertEqual(self.obj("gift/7.mp4")[0], b"the gift film", "the gift is untouched")

        code, out = self.go({"7": self.a, "8": self.b})
        self.assertIn("same bytes and day: 2; to upload: 0", out)
        self.assertNotIn("uploaded", out)

        mp4(self.b, b"B")  # re-cut
        code, out = self.go({"7": self.a, "8": self.b})
        self.assertIn("uploaded s8 (replace", out)
        self.assertNotIn("uploaded s7", out)
        self.assertEqual(self.obj("showcase/8.mp4")[0], Path(self.b).read_bytes())

        code, out = self.go({"7": self.a}, day="2026-12-04")  # wrong night fixed
        self.assertIn("uploaded s7 (replace", out)
        self.assertEqual(self.obj("showcase/7.mp4")[1], "2026-12-04")
        keys = sorted(o["Key"] for o in self.s3.list_objects_v2(Bucket=self.bucket)["Contents"])
        self.assertEqual(keys, ["gift/7.mp4", "showcase/7.mp4", "showcase/8.mp4"])
        self.assertEqual(code, 0)

    def test_other_videos_are_listed_and_a_wrong_one_comes_down(self):
        self.go({"7": self.a, "8": self.b})
        code, out = self.go({"8": self.b})
        self.assertIn("not in this map: s7", out)
        code, out = self.run_main(["--remove", "7"], s3=self.s3, bucket=self.bucket)
        self.assertIn("stored: s7", out)
        self.assertIn("dry run", out)
        self.assertIn("showcase/7.mp4", [o["Key"] for o in self.s3.list_objects_v2(Bucket=self.bucket)["Contents"]])
        code, out = self.run_main(["--remove", "7", "--go"], s3=self.s3, bucket=self.bucket)
        self.assertEqual(code, 0, out)
        self.assertIn("removed 1; still stored: none", out)
        keys = sorted(o["Key"] for o in self.s3.list_objects_v2(Bucket=self.bucket)["Contents"])
        self.assertEqual(keys, ["gift/7.mp4", "showcase/8.mp4"], "the gift stays")

    def test_a_file_gone_before_upload_names_only_the_id(self):
        real = ps.check_map
        def check_then_delete(entries, students):
            out = real(entries, students)
            os.remove(self.a)
            return out
        ps.check_map = check_then_delete
        self.addCleanup(setattr, ps, "check_map", real)
        code, out = self.go({"7": self.a})
        self.assertIn("s7: could not read the file (FileNotFoundError)", str(code))
        self.assertNotIn(self.tmp.name, str(code) + out)

    def test_a_stored_object_that_does_not_match_is_removed(self):
        real = ps.put
        ps.put = lambda *a: (real(*a), "0" * 32)[1]  # the store kept other bytes than were checked
        self.addCleanup(setattr, ps, "put", real)
        code, out = self.go({"7": self.a})
        self.assertIn("s7: stored object did not match the checked file (md5); removed it.", str(code))
        self.assertNotIn("Contents", self.s3.list_objects_v2(Bucket=self.bucket, Prefix="showcase/"))

    def test_changed_bytes_after_the_check_stop_the_run(self):
        real = ps.check_map
        def check_then_change(entries, students):
            out = real(entries, students)
            mp4(self.a, b"z")
            return out
        ps.check_map = check_then_change
        self.addCleanup(setattr, ps, "check_map", real)
        code, out = self.go({"7": self.a})
        # R2 refuses the PUT (Content-MD5, BadDigest); moto stores it and the ETag check stops the run.
        self.assertRegex(str(code), r"^s7: (upload refused or failed|stored object did not match)")
        self.assertNotIn(self.tmp.name, str(code) + out)
        self.assertNotIn("Contents", self.s3.list_objects_v2(Bucket=self.bucket, Prefix="showcase/"), "no unchecked bytes left")

    def test_dry_run_with_the_bucket_writes_nothing(self):
        code, out = self.run_main([self.write_map({"7": self.a}), "--day", DAY], s3=self.s3, bucket=self.bucket)
        self.assertEqual(code, 0)
        self.assertIn("dry run; pass --go to upload: s7 (new)", out)
        keys = [o["Key"] for o in self.s3.list_objects_v2(Bucket=self.bucket)["Contents"]]
        self.assertEqual(keys, ["gift/7.mp4"])


class TokenId(unittest.TestCase):
    """cf-job keys are account tokens: their id comes from the account verify route, a user token's from /user."""
    def serve(self, answers):
        import http.server
        import threading
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                body = answers.get(self.path)
                self.send_response(200 if body else 401)
                self.end_headers()
                self.wfile.write(json.dumps(body or {"success": False}).encode())

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}", seen

    def test_account_token(self):
        api, seen = self.serve({f"/accounts/{ps.ACCOUNT_ID}/tokens/verify": {"result": {"id": "acct-tok"}}})
        self.assertEqual(ps.token_id("t", api=api), "acct-tok")
        self.assertEqual(seen, [f"/accounts/{ps.ACCOUNT_ID}/tokens/verify"])

    def test_user_token(self):
        api, _ = self.serve({"/user/tokens/verify": {"result": {"id": "user-tok"}}})
        self.assertEqual(ps.token_id("t", api=api), "user-tok")

    def test_neither(self):
        api, _ = self.serve({})
        with self.assertRaises(SystemExit):
            ps.token_id("t", api=api)


if __name__ == "__main__":
    unittest.main()
