from __future__ import annotations

import contextlib
import shutil
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pptu.utils.click import CaseInsensitiveDict
from pptu.utils.log import eprint

if TYPE_CHECKING:
    from pptu.uploaders import Uploader


def _is_set(val: Any) -> bool:
    return val is not None and val != ""


class Config:
    def __init__(self, file: Path):
        try:
            with file.open("rb") as f:
                self._config = CaseInsensitiveDict(tomllib.load(f))
        except FileNotFoundError:
            file.parent.mkdir(parents=True, exist_ok=True)
            candidates: list[Path] = []
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass:
                candidates.append(Path(meipass) / "config.example.toml")
            candidates.append(Path(__file__).resolve().parents[2] / "config.example.toml")
            candidates.append(
                Path(__file__).resolve().parent.with_name("config.example.toml")
            )
            src = next((c for c in candidates if c.is_file()), None)
            if src is not None:
                shutil.copy(src, file)
            else:
                file.write_text("[default]\n", encoding="utf-8")
            with contextlib.suppress(OSError):
                file.chmod(0o600)
            eprint(f"Config file doesn't exist, created to: [cyan]{file}[/]", fatal=True)

    def get(
        self,
        tracker: Uploader | Literal["default"] | str,
        key: str,
        default: Any = None,
    ) -> Any:
        value: Any = None
        if isinstance(tracker, str) and tracker != "default":
            value = self._config.get(tracker, {}).get(key)
        elif tracker != "default":
            value = self._config.get(tracker.cli.name, {}).get(key)
            if not _is_set(value):
                value = self._config.get(tracker.cli.aliases[0], {}).get(key)

        if _is_set(value):
            return value

        defa = self._config.get("default", {}).get(key)
        if _is_set(defa):
            return defa

        return default
