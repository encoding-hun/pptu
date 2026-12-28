from __future__ import annotations

import os
import shutil
from pathlib import Path

from pptu.utils.collections import first_or_none


def which(*executables: str) -> Path | None:
    path_dirs = [
        os.path.normcase(os.path.normpath(p))
        for p in os.environ.get("PATH", "").split(os.pathsep)
        if p
    ]

    def _sort_key(path: Path) -> int:
        parent = os.path.normcase(os.path.normpath(str(path.parent)))
        return path_dirs.index(parent) if parent in path_dirs else len(path_dirs)

    return first_or_none(
        sorted(
            (Path(x) for x in (shutil.which(x) for x in executables) if x),
            key=_sort_key,
        ),
    )
