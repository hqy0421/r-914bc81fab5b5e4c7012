import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from stagevocab.library import synthetic
from stagevocab.motion import parse_clip
from stagevocab.movement.splice import plan, request
from stagevocab.web import make_server

A64 = "a" * 64
B64 = "b" * 64


def reclock(clip, delta, start=0, stop=None):
    frames = clip.record()["frames"][start:stop]
    return parse_clip({"frames": [
        {"at": frame["at"] + delta, "joints": frame["joints"]} for frame in frames]})


def chained(*clips):
    return parse_clip({"frames": [
        frame for clip in clips for frame in clip.record()["frames"]]})


def overlap_pair():
    """One session: wing at 0..1350, tail repeated at 675..1350, seed follows at 1425."""
    front = synthetic("wing")
    back = chained(reclock(front, 0, 9), reclock(synthetic("seed"), 1425))
    return front, back


def gap_pair():
    """One session: wing at 0..1350, nothing until seed starts at 1900."""
    return synthetic("wing"), reclock(synthetic("seed"), 1900)


def conflict_pair():
    """Same seam timestamps but the second device shows a different pose."""
    back = chained(reclock(synthetic("gather"), 0, 9), reclock(synthetic("wing"), 1425))
    return synthetic("wing"), back


def offset_conflict_pair():
    """Conflicting poses at nearby but distinct timestamps."""
    back = chained(reclock(synthetic("gather"), 30, 9), reclock(synthetic("seed"), 1425))
    return synthetic("wing"), back


class SplicePlanTests(unittest.TestCase):
    def test_overlap_dedupes_and_keeps_provenance(self):
        front, back = overlap_pair()
        result = plan(A64, B64, front, back)
        clip = result["clip"]
        self.assertEqual(len(clip.frames), 38)
        self.assertEqual(len(result["duplicates"]), 10)
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(result["gaps"], [])
        self.assertEqual(result["params"]["window_ms"], 38)
        streams = (front.frames, back.frames)
        for merged, item in zip(clip.frames, result["frames"]):
            self.assertEqual(merged, streams[item["segment"]][item["index"]])
        self.assertEqual(result["frames"][9]["also"], {"segment": 1, "index": 0, "at": 675})
        self.assertTrue(all(item["kept"]["segment"] == 0 for item in result["duplicates"]))
        self.assertTrue(all(item["dropped"]["segment"] == 1 for item in result["duplicates"]))

    def test_gap_at_seam_is_recorded(self):
        front, back = gap_pair()
        result = plan(A64, B64, front, back)
        self.assertEqual(result["duplicates"], [])
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(len(result["gaps"]), 1)
        gap = result["gaps"][0]
        self.assertEqual((gap["start"], gap["end"], gap["length"]), (1350, 1900, 550))
        self.assertTrue(gap["seam"])
        self.assertEqual((gap["after_frame"], gap["before_frame"]), (18, 19))
        self.assertEqual(gap["after"], {"segment": 0, "index": 18, "at": 1350})
        self.assertEqual(gap["before"], {"segment": 1, "index": 0, "at": 1900})

    def test_equal_time_conflict_keeps_lead_and_records_both(self):
        front, back = conflict_pair()
        result = plan(A64, B64, front, back)
        self.assertEqual(result["duplicates"], [])
        self.assertEqual(len(result["conflicts"]), 10)
        self.assertTrue(all(not item["both_kept"] for item in result["conflicts"]))
        self.assertTrue(all(item["distance"] > .2 for item in result["conflicts"]))
        self.assertEqual(len(result["clip"].frames), 38)
        for merged, item in zip(result["clip"].frames[:19], front.frames):
            self.assertEqual(merged, item)
        positions = [item["merged"] for item in result["conflicts"]]
        self.assertTrue(all(kept is not None and dropped is None for kept, dropped in positions))

    def test_offset_conflict_keeps_both_frames(self):
        front, back = offset_conflict_pair()
        result = plan(A64, B64, front, back)
        self.assertEqual(len(result["conflicts"]), 10)
        self.assertTrue(all(item["both_kept"] for item in result["conflicts"]))
        self.assertEqual(len(result["clip"].frames), 48)
        stamps = [frame.at for frame in result["clip"].frames]
        self.assertEqual(stamps, sorted(stamps))
        self.assertEqual(len(set(stamps)), len(stamps))
        self.assertIn(675, stamps)
        self.assertIn(705, stamps)

    def test_plan_is_deterministic(self):
        front, back = overlap_pair()
        one = plan(A64, B64, front, back)
        two = plan(A64, B64, front, back)
        self.assertEqual(one["clip"].identity, two["clip"].identity)

    def test_request_validation(self):
        with self.assertRaisesRegex(ValueError, "不同的源片"):
            request({"first": A64, "second": A64})
        with self.assertRaisesRegex(ValueError, "源片标识"):
            request({"second": B64})
        with self.assertRaisesRegex(ValueError, "未知值"):
            request({"first": A64, "second": B64, "extra": 1})
        with self.assertRaisesRegex(ValueError, "配对时间窗"):
            request({"first": A64, "second": B64, "window_ms": 0})
        with self.assertRaisesRegex(ValueError, "姿势配对容差"):
            request({"first": A64, "second": B64, "pose_tolerance": 9})
        with self.assertRaisesRegex(ValueError, "缺失判定倍数"):
            request({"first": A64, "second": B64, "gap_factor": 1})
        spec = request({"first": A64, "second": B64})
        self.assertIsNone(spec["window_ms"])
        self.assertEqual(spec["pose_tolerance"], .2)


class HTTPSpliceTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "lesson.sqlite3"
        self.server = make_server(self.path, "127.0.0.1", 0)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def stop(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def api(self, path, payload=None):
        args = {} if payload is None else {
            "data": json.dumps(payload).encode(), "headers": {"Content-Type": "application/json"}
        }
        with urlopen(Request(self.url + "/api" + path, **args), timeout=3) as response:
            return json.load(response)

    def import_pair(self, pair):
        front, back = pair
        first = self.api("/clips", front.record())["id"]
        second = self.api("/clips", back.record())["id"]
        return first, second, {"first": first, "second": second, "window_ms": None,
                               "pose_tolerance": .2, "gap_factor": 2.25}

    def test_preview_confirm_and_frame_provenance(self):
        front, back = overlap_pair()
        first, second, body = self.import_pair((front, back))
        preview = self.api("/splices/preview", body)
        self.assertEqual(len(preview["merged"]["frames"]), 38)
        self.assertEqual(len(preview["splice"]["duplicates"]), 10)
        self.assertEqual(preview["splice"]["gaps"], [])
        self.assertEqual([len(source["times"]) for source in preview["sources"]], [19, 29])
        merged_id = preview["id"]
        with self.assertRaises(HTTPError) as failure:
            self.api("/splices/" + merged_id)
        self.assertEqual(failure.exception.code, 404)
        confirmed = self.api("/splices", body)
        self.assertEqual(confirmed["id"], merged_id)
        self.assertEqual(self.api("/splices", body)["id"], merged_id)
        record = self.api("/splices/" + merged_id)
        self.assertEqual(len(record["frames"]), 38)
        sources = [self.api("/media/" + first)["frames"], self.api("/media/" + second)["frames"]]
        merged = self.api("/media/" + merged_id)["frames"]
        for frame, item in zip(merged, record["frames"]):
            self.assertEqual(frame, sources[item["segment"]][item["index"]])
        originals = json.loads(json.dumps({"front": front.record(), "back": back.record()}))
        self.assertEqual(sources[0], originals["front"]["frames"])
        self.assertEqual(sources[1], originals["back"]["frames"])
        inspected = self.api("/clips/" + merged_id)
        self.assertEqual(inspected["splice"]["segments"][0]["id"], first)
        self.assertEqual(inspected["splice"]["segments"][1]["id"], second)
        self.assertTrue(inspected["ranking"])
        review = self.api("/reviews", {"clip_id": merged_id, "word_id": "wing",
                                       "rationale": "拼接后查词"})
        self.assertIn("id", review)

    def test_gap_stays_visible_after_confirm(self):
        front, back = gap_pair()
        first, second, body = self.import_pair((front, back))
        confirmed = self.api("/splices", body)
        gaps = confirmed["splice"]["gaps"]
        self.assertEqual(len(gaps), 1)
        self.assertEqual((gaps[0]["start"], gaps[0]["end"], gaps[0]["length"]), (1350, 1900, 550))
        self.assertTrue(gaps[0]["seam"])
        timeline = self.api("/classroom/clips/" + confirmed["id"] + "/timeline")
        flagged = [flag for flag in timeline["flags"] if flag["kind"] == "不等间隔"]
        self.assertTrue(any(flag["actual"] == 550 for flag in flagged))

    def test_seam_demos_splice_into_lookup_ready_clip(self):
        front = self.api("/demos/seam-front")
        back = self.api("/demos/seam-back")
        body = {"first": front["id"], "second": back["id"], "window_ms": None,
                "pose_tolerance": .2, "gap_factor": 2.25}
        preview = self.api("/splices/preview", body)
        self.assertEqual(len(preview["splice"]["duplicates"]), 2)
        self.assertEqual(len(preview["splice"]["gaps"]), 1)
        self.assertEqual(preview["splice"]["gaps"][0]["length"], 250)
        confirmed = self.api("/splices", body)
        self.assertEqual(confirmed["id"], preview["id"])
        self.assertTrue(self.api("/clips/" + confirmed["id"])["ranking"])

    def test_splice_rejects_bad_requests(self):
        front, back = overlap_pair()
        first, second, _ = self.import_pair((front, back))
        cases = [
            ({"first": first, "second": first}, 400),
            ({"first": first}, 400),
            ({"first": first, "second": A64}, 404),
            ({"first": first, "second": second, "window_ms": 0}, 400),
            ({"first": first, "second": second, "pose_tolerance": 9}, 400),
            ({"first": first, "second": second, "extra": 1}, 400),
        ]
        for body, code in cases:
            with self.subTest(body=body), self.assertRaises(HTTPError) as failure:
                self.api("/splices/preview", body)
            self.assertEqual(failure.exception.code, code)


if __name__ == "__main__":
    unittest.main()
