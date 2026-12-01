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

    def test_a_good_map_is_proven(self):
        rows, problems = ps.check_map([("7", self.a), ("8", self.b)], STUDENTS)
        self.assertEqual(problems, {})
        self.assertEqual([sid for sid, _ in rows], [7, 8])

    def test_each_bad_row_is_refused(self):
        text = self.dir / "notes.mp4"
        text.write_text("not a video at all")
        cases = {
            "unknown id": ([("99", self.a)], "s99"),
            "instructor": ([("9", self.a)], "s9"),
            "no roster email": ([("10", self.a)], "s10"),
            "not an id": ([("ana", self.a)], "entry 1"),
            "relative path": ([("7", "talk-a.mp4")], "s7"),
            "missing file": ([("7", str(self.dir / "gone.mp4"))], "s7"),
            "not an mp4": ([("7", str(text))], "s7"),
            "id twice": ([("7", self.a), ("7", self.b)], "s7"),
            "one file for two students": ([("7", self.a), ("8", self.a)], "s8"),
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

    def test_dry_run_with_the_bucket_writes_nothing(self):
        code, out = self.run_main([self.write_map({"7": self.a}), "--day", DAY], s3=self.s3, bucket=self.bucket)
        self.assertEqual(code, 0)
        self.assertIn("dry run; pass --go to upload: s7 (new)", out)
        keys = [o["Key"] for o in self.s3.list_objects_v2(Bucket=self.bucket)["Contents"]]
        self.assertEqual(keys, ["gift/7.mp4"])


if __name__ == "__main__":
    unittest.main()
