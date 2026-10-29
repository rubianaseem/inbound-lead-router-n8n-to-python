"""Run state kept between runs: which submissions are done, and where each
round-robin pointer is. n8n keeps this in workflow static data; we keep a JSON file."""
import json
from pathlib import Path


class RunState:
    def __init__(self, path):
        self.path = Path(path)
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            data = {}
        self.processed = set(data.get("processed", []))
        self.rr = data.get("round_robin", {})

    def seen(self, key):
        return key in self.processed

    def mark(self, key):
        self.processed.add(key)

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"processed": sorted(self.processed), "round_robin": self.rr}, indent=2),
            encoding="utf-8",
        )
