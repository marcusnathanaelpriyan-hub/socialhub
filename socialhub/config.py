"""Settings, read from environment variables or a .env file in the project folder."""
import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent


def load_env(path=None):
    """Minimal .env reader. Real environment variables win over the file."""
    path = Path(path or ROOT / ".env")
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


def env(key, default=""):
    return os.environ.get(key, "").strip() or default


def flag(key, default=False):
    value = env(key).lower()
    return default if not value else value in ("1", "true", "yes", "on")


@dataclass
class Settings:
    platforms: list = field(default_factory=lambda: ["demo"])
    db_path: Path = ROOT / "data" / "socialhub.db"
    rules_path: Path = ROOT / "reply_rules.json"
    tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("Europe/Berlin"))
    max_attempts: int = 4
    max_late_hours: float = 12
    auto_reply: bool = False

    @classmethod
    def load(cls):
        load_env()
        names = [p.strip().lower() for p in env("PLATFORMS", "demo").split(",") if p.strip()]
        return cls(
            platforms=names,
            db_path=Path(env("DB_PATH", str(ROOT / "data" / "socialhub.db"))),
            rules_path=Path(env("RULES_PATH", str(ROOT / "reply_rules.json"))),
            tz=ZoneInfo(env("TIMEZONE", "Europe/Berlin")),
            max_attempts=int(env("MAX_ATTEMPTS", "4")),
            max_late_hours=float(env("MAX_LATE_HOURS", "12")),
            auto_reply=flag("AUTO_REPLY"),
        )
