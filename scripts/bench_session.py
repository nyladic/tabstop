"""A synthetic Claude Code session file for the read-path benchmark, and a percentile helper."""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

SESSION = "bench0000-0000-0000-0000-000000000000"


def slug(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]


class Session:
    """A synthetic session file that grows by one prompt and one reply (about 1 KB) per step."""

    def __init__(self, transcripts: Path, folder: str):
        self.path = transcripts / slug(folder) / f"{SESSION}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.folder, self.count, self.at = (
            folder,
            0,
            datetime.now(timezone.utc) - timedelta(hours=1),
        )

    def append(self, who_only: str | None = None) -> None:
        lines = []
        for who in (who_only,) if who_only else ("user", "assistant"):
            self.count += 1
            self.at += timedelta(seconds=1)
            text = f"{who} line {self.count} " + "benchmark words " * 60
            entry = {
                "uuid": f"b-{self.count}",
                "cwd": self.folder,
                "timestamp": self.at.isoformat().replace("+00:00", "Z"),
                "type": who,
                "message": {
                    "role": who,
                    "content": text if who == "user" else [{"type": "text", "text": text}],
                },
            }
            if who == "user":
                entry["turnOrigin"] = "human"
            lines.append(json.dumps(entry))
        with self.path.open("a") as file:
            file.write("\n".join(lines) + "\n")
