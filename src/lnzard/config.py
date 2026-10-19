from dataclasses import dataclass
from pathlib import Path
import math
import yaml


@dataclass(frozen=True)
class Config:
    source_dir: Path
    destination_dir: Path
    state_dir: Path
    stable_seconds: float = 30
    scan_interval: float = 15
    ffprobe: str = "ffprobe"
    probe_timeout: float = 60

    @classmethod
    def load(cls, filename):
        with open(filename, encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
        if not isinstance(data, dict):
            raise ValueError("設定はYAMLのマッピングで指定してください")
        for key in ("source_dir", "destination_dir", "state_dir"):
            data[key] = Path(data[key]).expanduser().resolve()
        config = cls(**data)
        config.validate()
        return config

    def validate(self):
        paths = [self.source_dir.resolve(), self.destination_dir.resolve(), self.state_dir.resolve()]
        for i, left in enumerate(paths):
            for right in paths[i + 1:]:
                if left == right or left in right.parents or right in left.parents:
                    raise ValueError("入力・保存先・履歴フォルダは互いに独立させてください")
        # Common macOS synchronization roots; custom sync roots still require user verification.
        for path in paths[1:]:
            for root in (Path.home() / "Library/CloudStorage", Path.home() / "Library/Mobile Documents"):
                if path == root or root in path.parents:
                    raise ValueError("保存先・履歴はクラウド同期対象外にしてください")
        for name in ("stable_seconds", "scan_interval", "probe_timeout"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} は正の有限数にしてください")
