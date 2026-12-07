"""Join two same-clock capture segments without hiding seams, conflicts, or gaps."""

from bisect import bisect_left
from math import dist
from statistics import median

from stagevocab.catalog.fields import number, sha
from stagevocab.movement.motion import Clip, body_points

DEFAULT_POSE_TOLERANCE = .2
DEFAULT_GAP_FACTOR = 2.25
MAX_FRAMES = 900
FIELDS = {"first", "second", "window_ms", "pose_tolerance", "gap_factor"}


def request(raw):
    if not isinstance(raw, dict) or set(raw) - FIELDS:
        raise ValueError("拼接条件字段不全或存在未知值。")
    first, second = sha(raw.get("first")), sha(raw.get("second"))
    if first == second:
        raise ValueError("请选择两段不同的源片。")
    window = raw.get("window_ms")
    if window is not None:
        window = number(window, 1, 5000, "配对时间窗", True)
    tolerance = number(raw.get("pose_tolerance", DEFAULT_POSE_TOLERANCE), .01, 5, "姿势配对容差")
    factor = number(raw.get("gap_factor", DEFAULT_GAP_FACTOR), 1.1, 20, "缺失判定倍数")
    return {"first": first, "second": second, "window_ms": window,
            "pose_tolerance": tolerance, "gap_factor": factor}


def pose_distance(one, other):
    """Largest shoulder-width-normalized joint displacement between two frames."""
    return max(dist(a, b) for a, b in zip(body_points(one), body_points(other)))


def _steps(frames):
    return [b.at - a.at for a, b in zip(frames, frames[1:])]


def _pair(first, second, window):
    """Pair cross-segment frames nearest in time within the window, one-to-one."""
    times = [frame.at for frame in second]
    candidates = []
    for i, frame in enumerate(first):
        stop = bisect_left(times, frame.at)
        j = stop - 1
        while j >= 0 and frame.at - second[j].at <= window:
            candidates.append((abs(frame.at - second[j].at), i, j))
            j -= 1
        j = stop
        while j < len(second) and second[j].at - frame.at <= window:
            candidates.append((abs(frame.at - second[j].at), i, j))
            j += 1
    candidates.sort()
    pairs, used_first, used_second = [], set(), set()
    for _, i, j in candidates:
        if i not in used_first and j not in used_second:
            pairs.append((i, j))
            used_first.add(i)
            used_second.add(j)
    return pairs, used_first, used_second


def plan(first_id, second_id, first, second, window_ms=None,
         pose_tolerance=DEFAULT_POSE_TOLERANCE, gap_factor=DEFAULT_GAP_FACTOR):
    """Merge two same-clock segments; every kept frame stays traceable to its origin."""
    if window_ms is None:
        window_ms = max(1, round(median(_steps(first.frames) + _steps(second.frames)) / 2))
    pairs, used_first, used_second = _pair(first.frames, second.frames, window_ms)
    lead = 0 if first.frames[0].at <= second.frames[0].at else 1
    streams = (first.frames, second.frames)
    kept, duplicates, conflicts = [], [], []
    for i, j in pairs:
        refs = ({"segment": 0, "index": i, "at": first.frames[i].at},
                {"segment": 1, "index": j, "at": second.frames[j].at})
        distance = round(pose_distance(first.frames[i], second.frames[j]), 4)
        if distance <= pose_tolerance:
            keep, drop = refs[lead], refs[1 - lead]
            kept.append({**keep, "also": drop})
            duplicates.append({"kept": keep, "dropped": drop, "distance": distance})
        elif refs[0]["at"] == refs[1]["at"]:
            keep, drop = refs[lead], refs[1 - lead]
            kept.append({**keep, "also": None})
            conflicts.append({"first": refs[0], "second": refs[1],
                              "distance": distance, "both_kept": False})
        else:
            kept.extend(({**refs[0], "also": None}, {**refs[1], "also": None}))
            conflicts.append({"first": refs[0], "second": refs[1],
                              "distance": distance, "both_kept": True})
    for segment, used in enumerate((used_first, used_second)):
        for index, frame in enumerate(streams[segment]):
            if index not in used:
                kept.append({"segment": segment, "index": index, "at": frame.at, "also": None})
    kept.sort(key=lambda item: (item["at"], item["segment"], item["index"]))
    stamps = [item["at"] for item in kept]
    if any(b <= a for a, b in zip(stamps, stamps[1:])):
        raise ValueError("拼接结果时间轴存在冲突，无法接续。")
    if len(kept) > MAX_FRAMES:
        raise ValueError("拼接后超过 900 帧上限，请分段处理。")
    clip = Clip(tuple(streams[item["segment"]][item["index"]] for item in kept))
    position = {(item["segment"], item["index"]): row
                for row, item in enumerate(kept)}
    for item in duplicates:
        item["frame"] = position[(item["kept"]["segment"], item["kept"]["index"])]
    for item in conflicts:
        item["merged"] = [position.get((ref["segment"], ref["index"]))
                          for ref in (item["first"], item["second"])]
    frames = clip.frames
    steps = _steps(frames)
    normal = median(steps) if steps else 0
    gaps = []
    for row, length in enumerate(steps):
        if length > normal * gap_factor:
            gaps.append({
                "start": frames[row].at, "end": frames[row + 1].at, "length": length,
                "after_frame": row, "before_frame": row + 1,
                "seam": kept[row]["segment"] != kept[row + 1]["segment"],
                "after": {key: kept[row][key] for key in ("segment", "index", "at")},
                "before": {key: kept[row + 1][key] for key in ("segment", "index", "at")},
            })
    return {
        "clip": clip,
        "params": {"window_ms": window_ms, "pose_tolerance": pose_tolerance,
                   "gap_factor": gap_factor},
        "segments": [
            {"id": first_id, "role": "第一段", "lead": lead == 0,
             "frames": len(first.frames),
             "start": first.frames[0].at, "end": first.frames[-1].at},
            {"id": second_id, "role": "第二段", "lead": lead == 1,
             "frames": len(second.frames),
             "start": second.frames[0].at, "end": second.frames[-1].at},
        ],
        "frames": kept,
        "duplicates": duplicates,
        "conflicts": conflicts,
        "gaps": gaps,
        "clock": {"start": frames[0].at, "end": frames[-1].at},
    }


def provenance(result):
    """JSON-stable provenance view of a splice plan, without the merged frames."""
    return {key: result[key]
            for key in ("params", "segments", "frames", "duplicates", "conflicts", "gaps", "clock")}
