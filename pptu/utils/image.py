from __future__ import annotations

import contextlib
import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import niquests
import oxipng
from PIL import Image
from rich.console import Console
from rich.markup import escape
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    TaskProgressColumn,
    TextColumn,
    TimeRemainingColumn,
)

from pptu.utils.log import eprint, print, wprint

if TYPE_CHECKING:
    from pptu.uploaders import Uploader


@lru_cache(maxsize=128)
def _cached_upload_keksh(
    file_path: Path,
    mtime: float,
    api_key: str | None,
    uploader_ref: ImgUploader,
) -> str | None:
    if mtime <= 0:
        return None

    headers = {"x-kek-auth": api_key} if api_key else {}
    with file_path.open("rb") as fd:
        r = uploader_ref.session.post(
            url="https://kek.sh/api/v1/posts",
            headers=headers,
            files={"file": fd},
            timeout=60,
        )
        r.raise_for_status()
        return f"https://i.kek.sh/{r.json()['filename']}"


@lru_cache(maxsize=128)
def _cached_upload_ptpimg(
    file_path: Path,
    mtime: float,
    api_key: str | None,
    uploader_ref: ImgUploader,
) -> str | None:
    if mtime <= 0:
        return None

    with file_path.open("rb") as fd:
        r = uploader_ref.session.post(
            url="https://ptpimg.me/upload.php",
            files={"file-upload[]": fd},
            data={"api_key": api_key},
            headers={"Referer": "https://ptpimg.me/index.php"},
            timeout=60,
        )
        r.raise_for_status()
        res_data = r.json()
        return f"https://ptpimg.me/{res_data[0]['code']}.{res_data[0]['ext']}"


class ImgUploader:
    def __init__(self, tracker: Uploader, *, anonymous: bool = False):
        self.tracker = tracker
        self.uploader = tracker.config.get(tracker, "img_uploader")
        self.api_key = tracker.config.get("default", f"{self.uploader}_api_key", None)
        if anonymous:
            if self.uploader in {"ptpimg", "hdbimg"}:
                wprint(f"{self.uploader} isn't anonymous, using kek.sh instead.")
            self.uploader = "keksh"
            self.api_key = None
        self.session = niquests.Session(retries=3, disable_http3=True)
        if tracker.proxy:
            self.session.proxies.update({"all": tracker.proxy})

    # Equal by host+key so the lru_cache upload cache hits across trackers.
    def __hash__(self) -> int:
        return hash((self.uploader, self.api_key))

    def __eq__(self, other: object) -> bool:
        return isinstance(other, ImgUploader) and (self.uploader, self.api_key) == (
            other.uploader,
            other.api_key,
        )

    def hdbimg(self, files: list[Path], thumbnail_width: int, name: str) -> list[Any]:
        if self.tracker.cli.name != "HDBits":
            eprint("HDBImg uploader can only be used for HDBits!")
            return []

        if not files:
            return []

        with (
            Console().status("Uploading snapshots..."),
            contextlib.ExitStack() as stack,
        ):
            r = self.tracker.session.post(
                url="https://img.hdbits.org/upload_api.php",
                files={
                    **{
                        f"images_files[{i}]": stack.enter_context(  # type: ignore[misc]
                            snap.open("rb")
                        )
                        for i, snap in enumerate(files)
                    },
                    "thumbsize": f"w{thumbnail_width}",
                    "galleryoption": "1",
                    "galleryname": name,
                },
                timeout=60,
            )
        if res := r.text:
            if res.startswith("error"):
                error = re.sub(r"^error: ", "", res)
                eprint(f"Snapshot upload failed: [cyan]{error}[/cyan]")
                return []

            return res.split()
        return []

    def keksh(self, files: list[Path]) -> list[Any]:
        if not files:
            return []

        results = []
        with Progress(
            TextColumn("[progress.description]{task.description}[/]"),
            BarColumn(),
            MofNCompleteColumn(),
            TaskProgressColumn(),
            TimeRemainingColumn(elapsed_when_finished=True),
        ) as progress:
            for snap in progress.track(files, description="Uploading snapshots"):
                try:
                    url = _cached_upload_keksh(
                        snap, snap.stat().st_mtime, self.api_key, self
                    )
                    if url:
                        results.append(url)
                except Exception as e:
                    wprint(f"Failed to upload {snap.name} to kek.sh: {escape(str(e))}")

        return results

    def ptpimg(self, files: list[Path]) -> list[Any]:
        if not files:
            return []

        results = []
        with Progress(
            TextColumn("[progress.description]{task.description}[/]"),
            BarColumn(),
            MofNCompleteColumn(),
            TaskProgressColumn(),
            TimeRemainingColumn(elapsed_when_finished=True),
        ) as progress:
            for snap in progress.track(files, description="Uploading snapshots"):
                try:
                    url = _cached_upload_ptpimg(
                        snap, snap.stat().st_mtime, self.api_key, self
                    )
                    if url:
                        results.append(url)
                except Exception as e:
                    wprint(f"Failed to upload {snap.name} to ptpimg: {escape(str(e))}")

        return results

    def upload(
        self,
        files: list[Path],
        thumbnail_width: int | None = None,
        name: str | None = None,
    ) -> list[Any]:
        if self.uploader == "keksh":
            return self.keksh(files)
        elif self.uploader == "ptpimg":
            return self.ptpimg(files)
        elif self.uploader == "hdbimg":
            return self.hdbimg(files, thumbnail_width or 220, name or "")
        else:
            if not self.uploader:
                wprint("Img uploader missing from config!")
            else:
                wprint("Set Img uploader doesn't exist!")

        return []


def generate_thumbnails(
    snapshots: list[Path],
    width: int = 300,
    file_type: str = "png",
    *,
    progress_obj: Progress | None = None,
) -> list[Path]:
    width = int(width)
    print(f"Using thumbnail width: [bold cyan]{width}[/]")

    thumbnails = []

    with progress_obj or Progress(
        TextColumn("[progress.description]{task.description}[/]"),
        BarColumn(),
        MofNCompleteColumn(),
        TaskProgressColumn(),
        TimeRemainingColumn(elapsed_when_finished=True),
    ) as progress:
        for snap in progress.track(snapshots, description="Generating thumbnails"):
            thumb = snap.with_name(f"{snap.stem}_thumb_{width}.{file_type}")
            if not thumb.exists():
                with Image.open(snap) as img:
                    img.convert("RGB").resize(
                        (width, max(1, round(img.height / (img.width / width)))),
                        Image.Resampling.LANCZOS,
                    ).save(thumb, quality=92)
                if file_type == "png":
                    oxipng.optimize(thumb)

            thumbnails.append(thumb)

    return thumbnails
