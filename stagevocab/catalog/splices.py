"""Confirmed splices: durable provenance from every kept frame back to its origin."""

import json

from stagevocab.catalog.collections import timestamp
from stagevocab.movement.splice import plan, provenance, request

SCHEMA = """
CREATE TABLE IF NOT EXISTS splices (
 clip_id TEXT NOT NULL PRIMARY KEY REFERENCES clips(id), value TEXT NOT NULL
);
"""


class Splices:
    def __init__(self, library):
        self.library = library
        with library.write() as db:
            db.executescript(SCHEMA)

    def prepare(self, raw):
        spec = request(raw)
        first = self.library.get(spec["first"])
        second = self.library.get(spec["second"])
        result = plan(spec["first"], spec["second"], first, second,
                      spec["window_ms"], spec["pose_tolerance"], spec["gap_factor"])
        return result, (first, second)

    def preview(self, raw):
        result, (first, second) = self.prepare(raw)
        return {"id": result["clip"].identity, "merged": result["clip"].record(),
                "splice": provenance(result),
                "sources": [{"id": result["segments"][0]["id"],
                             "times": [frame.at for frame in first.frames]},
                            {"id": result["segments"][1]["id"],
                             "times": [frame.at for frame in second.frames]}]}

    def confirm(self, raw):
        result, _ = self.prepare(raw)
        record = {**provenance(result), "created": timestamp()}
        clip_id = self.library.put(result["clip"])
        with self.library.write() as db:
            db.execute("INSERT OR IGNORE INTO splices VALUES (?, ?)",
                       (clip_id, json.dumps(record, ensure_ascii=False)))
        return {"id": clip_id, "splice": record}

    def find(self, clip_id):
        with self.library.write() as db:
            row = db.execute("SELECT value FROM splices WHERE clip_id = ?", (clip_id,)).fetchone()
        return json.loads(row["value"]) if row is not None else None
