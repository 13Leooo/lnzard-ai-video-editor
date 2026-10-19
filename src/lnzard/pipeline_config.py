from dataclasses import dataclass
from pathlib import Path
import math
import yaml

from .config import Config
from .edit_plan import MODES
from .reuse_history import MODES as REUSE_MODES


@dataclass(frozen=True)
class PipelineConfig:
    drive_root: Path
    local_root: Path
    stable_seconds: float = 30
    scan_interval: float = 15
    min_free_gb: float = 5
    seconds: int = 30
    bgm: str | None = None
    reuse_mode: str = "prefer_unused"
    port: int = 8765

    @property
    def inbox(self): return self.drive_root / "INBOX"
    @property
    def music(self): return self.drive_root / "MUSIC"
    @property
    def output(self): return self.drive_root / "OUTPUT"
    @property
    def failed(self): return self.drive_root / "FAILED"
    @property
    def vault(self): return self.local_root / "originals"
    @property
    def music_vault(self): return self.local_root / "music"
    @property
    def state(self): return self.local_root / "state"
    @property
    def jobs(self): return self.local_root / "jobs"
    @property
    def history_db(self): return self.state / "smart_reuse.sqlite3"

    @classmethod
    def load(cls, filename):
        data = yaml.safe_load(Path(filename).expanduser().read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("設定はYAMLオブジェクトにしてください")
        for key in ("drive_root", "local_root"):
            data[key] = Path(data[key]).expanduser().resolve()
        config = cls(**data)
        config.validate()
        return config

    def validate(self):
        drive, local = self.drive_root.resolve(), self.local_root.resolve()
        if drive == local or drive in local.parents or local in drive.parents:
            raise ValueError("Driveとローカル保管庫は互いに独立したフォルダにしてください")
        Config(self.inbox, self.vault, self.state / "ingest", self.stable_seconds, self.scan_interval).validate()
        if isinstance(self.min_free_gb, bool) or not math.isfinite(self.min_free_gb) or self.min_free_gb < 0:
            raise ValueError("min_free_gbは0以上の有限数にしてください")
        if type(self.port) is not int or not 1024 <= self.port <= 65535:
            raise ValueError("portは1024〜65535にしてください")
        validate_settings({"seconds": self.seconds, "bgm": self.bgm, "reuse_mode": self.reuse_mode})

    def prepare(self):
        self.validate()
        for path in (self.vault, self.music_vault, self.state, self.jobs):
            if path.is_symlink() or path.resolve().parent != self.local_root.resolve():
                raise ValueError("ローカル保存先のサブフォルダに外部リンクは使えません")
            path.mkdir(parents=True, exist_ok=True)
            if self.drive_root.resolve() in path.resolve().parents:
                raise ValueError("ローカル保存先がDrive内にリンクしています")

    def check_drive(self):
        for folder in (self.inbox, self.music, self.output, self.failed):
            if not folder.is_dir() or folder.is_symlink() or folder.resolve().parent != self.drive_root.resolve():
                raise ValueError(f"Drive同期フォルダが利用できません（自動作成しません）: {folder}")


def validate_settings(settings):
    if set(settings) - {"seconds", "bgm", "reuse_mode", "rights"}:
        raise ValueError("未対応の設定項目です")
    if type(settings.get("seconds")) is not int or settings["seconds"] not in MODES:
        raise ValueError("編集尺は15/30/45/60/75/90秒にしてください")
    if settings.get("reuse_mode") not in REUSE_MODES:
        raise ValueError("SMART REUSEモードが不正です")
    bgm = settings.get("bgm")
    if bgm is not None and (not isinstance(bgm, str) or not bgm or Path(bgm).name != bgm or "/" in bgm or "\\" in bgm or Path(bgm).suffix.lower() not in {".wav", ".mp3"}):
        raise ValueError("BGMはMUSIC直下のMP3/WAVファイル名またはnullにしてください")
    if "rights" in settings and not isinstance(settings["rights"], dict):
        raise ValueError("rightsはJSONオブジェクトにしてください")
