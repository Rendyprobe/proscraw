import json
from pathlib import Path
from typing import Set


class DownloadState:
    """Menyimpan daftar ID video yang sudah diunduh."""

    def __init__(self, state_file: Path):
        self.state_file = state_file
        self._ids: Set[str] = set()
        self.load()

    @property
    def ids(self) -> Set[str]:
        return self._ids

    def load(self) -> None:
        if not self.state_file.exists():
            self._ids = set()
            return
        try:
            with self.state_file.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
                self._ids = set(data)
        except (json.JSONDecodeError, OSError):
            self._ids = set()

    def save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        with self.state_file.open("w", encoding="utf-8") as handle:
            json.dump(sorted(self._ids), handle, indent=2)

    def has(self, video_id: str) -> bool:
        return video_id in self._ids

    def add(self, video_id: str) -> None:
        self._ids.add(video_id)
