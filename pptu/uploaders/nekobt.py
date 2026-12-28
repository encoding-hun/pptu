from __future__ import annotations

import base64
import html
import re
import sys
import urllib.parse
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import cloup
from beaupy import select_multiple
from guessit import guessit
from langcodes import Language
from niquests.cookies import RequestsCookieJar
from pymediainfo import MediaInfo
from rich import print as rprint
from rich.markup import escape
from rich.prompt import Prompt
from rich.status import Status
from rich.tree import Tree

from pptu.uploaders import Uploader
from pptu.utils import is_close_match
from pptu.utils.anilist import (
    extract_name_from_filename,
    process_anilist_info,
)
from pptu.utils.click import comma_separated_param
from pptu.utils.collections import as_list, first_or_else
from pptu.utils.image import ImgUploader
from pptu.utils.log import eprint, print, wprint
from pptu.utils.mal import process_mal_info
from pptu.utils.regex import find
from pptu.utils.telegram import send_telegram_message
from pptu.utils.torrent import public_torrent_bytes

if TYPE_CHECKING:
    from pathlib import Path

    from niquests import Response


class nekoBT(Uploader):
    randomize_infohash = False
    needs_login = False

    VIDEO_CODEC_MAP: dict[str, int] = {
        "AVC": 1,  # H.264
        "HEVC": 2,  # H.265
        "AV1": 3,
        "VP9": 4,
        "MPEG-2": 5,
        "XviD": 6,
        "WMV": 7,
        "VC-1": 8,
        "Other": 0,
    }
    VIDEO_TYPE_MAP: dict[str, int] = {
        "Hybrid": 15,
        "BD - Remux": 14,
        "BD - Encode": 13,
        "BD - Mini": 12,
        "BD - Disc": 11,
        "WEB-DL": 9,
        "WEB - Encode": 8,
        "WEB - Mini": 7,
        "DVD - Encode": 6,
        "DVD - Remux": 5,
        "DVD - Disc": 16,
        "TV - Raw": 4,
        "TV - Encode": 3,
        "LaserDisc": 2,
        "VHS": 1,
        "Other": 0,
    }
    _VIDEO_TYPE_PATTERNS: list[tuple[str, int]] = [
        # Order matters — more specific patterns first
        (r"\bbd.?remux\b", 14),  # BD - Remux
        (r"\bbd.?mini\b", 12),  # BD - Mini
        (r"\bbd.?disc\b", 11),  # BD - Disc
        (r"\bbd.?(enc(ode)?|rip)\b", 13),  # BD - Encode
        (r"\bweb-?dl\b", 9),  # WEB-DL
        (r"\bweb.?mini\b", 7),  # WEB - Mini
        (r"\bweb.?(enc(ode)?|rip)\b", 8),  # WEB - Encode
        (r"\bdvd.?remux\b", 5),  # DVD - Remux
        (r"\bdvd.?disc\b", 16),  # DVD - Disc
        (r"\bdvd.?(enc(ode)?|rip)\b", 6),  # DVD - Encode
        (r"\btv.?raw\b", 4),  # TV - Raw
        (r"\btv.?(enc(ode)?|rip)\b", 3),  # TV - Encode
        (r"\bhybrid\b", 15),  # Hybrid
        (r"\blaserdisc\b", 2),  # LaserDisc
        (r"\bvhs\b", 1),  # VHS
    ]
    LANG_CONVERT: dict[str, str] = {
        "jp": "ja",
        "eng": "en",
        "en-jp": "enm",
        "spa-419": "es-419",
        "es": "es-es",
        "pt": "pt-pt",
        "fr": "fr-fr",
        "tg": "fil",
        "nb": "no",
        "nn": "no",
        "ar-SA": "ar",
    }

    @staticmethod
    @cloup.command(
        name="nekoBT",
        aliases=["nBT"],
        short_help="https://nekobt.to/",
        help=__doc__,
    )
    @cloup.option_group(
        "Release Metadata",
        cloup.option(
            "-b",
            "--batch",
            is_flag=True,
            default=False,
            help="This is a batch torrent, it has all episodes of a whole season.",
        ),
        cloup.option(
            "-m",
            "--movie",
            is_flag=True,
            default=False,
            help="This torrent only contains a movie.",
        ),
        cloup.option(
            "-vt",
            "--video-type",
            type=cloup.Choice([str(i) for i in range(17)]),
            metavar="ID",
            default=None,
            help="Set video type with ID. (https://wiki.nekobt.to/info/metadata/#video-type)",
        ),
        cloup.option(
            "-d",
            "--database",
            type=cloup.Choice(["anilist", "myanimelist", "mal"]),
            default=None,
            help="Select database to fetch anime title (anilist or myanimelist).",
        ),
        cloup.option(
            "-l",
            "--link",
            type=str,
            metavar="URL",
            default=None,
            help="AniList or MyAnimeList link to use for title.",
        ),
        cloup.option(
            "-npi",
            "--no-plus-info",
            is_flag=True,
            default=False,
            help="Skip romaji title and 'Multi-Subs' in display name",
        ),
    )
    @cloup.option_group(
        "Translation & Subtitles",
        cloup.option(
            "-sl",
            "--sub-level",
            type=cloup.Choice(["-1", "0", "1", "2", "3"]),
            metavar="LEVEL",
            default="0",
            help="Set subtitle level (-1 = no subs). Default: 0.",
        ),
        cloup.option(
            "-mtl",
            "--machine-translation",
            is_flag=True,
            default=False,
            help="The release uses machine translation for their fansubs.",
        ),
        cloup.option(
            "-ot",
            "--original-translation",
            is_flag=True,
            default=False,
            help="Release uses original translation for their fansubs.",
        ),
        cloup.option(
            "-hs",
            "--hardsub",
            is_flag=True,
            default=False,
            help="The fansubs are hardsubbed ('burnt in') into the video.",
        ),
        cloup.option(
            "-flo",
            "--fansub-langs-only",
            default="",
            callback=comma_separated_param,
            metavar="LANG",
            help="Subtitle languages to set as fansub only. (Comma-separated)",
        ),
        cloup.option(
            "-flt",
            "--fansub-langs-too",
            default="",
            callback=comma_separated_param,
            metavar="LANG",
            help="Subtitle languages to set as fansub too. (Comma-separated)",
        ),
    )
    @cloup.option_group(
        "Group Information",
        cloup.option(
            "-pg",
            "--primary-group",
            default="",
            metavar="GROUP",
            help="Primary group, if not set in config.",
        ),
        cloup.option(
            "-pgm",
            "--primary-group-members",
            default="",
            callback=comma_separated_param,
            metavar="NAME",
            help="Primary group members. (Comma-separated)",
        ),
        cloup.option(
            "-sg",
            "--secondary-groups",
            default="",
            callback=comma_separated_param,
            metavar="GROUPS;;ROLE",
            help="Secondary groups. (Comma-separated)",
        ),
    )
    @cloup.option_group(
        "Upload Options",
        cloup.option(
            "-iw",
            "--ignore-warnings",
            is_flag=True,
            default=False,
            help="Ignore validation warnings, and upload.",
        ),
        cloup.option(
            "-hi",
            "--hidden",
            is_flag=True,
            default=False,
            help="Hidden Torrent.",
        ),
        cloup.option(
            "-a",
            "--anonymous",
            is_flag=True,
            default=False,
            help="Upload Anonymously.",
        ),
    )
    @cloup.pass_context
    def cli(ctx: cloup.Context, /, **kwargs: Any) -> nekoBT:
        return nekoBT(ctx, SimpleNamespace(**kwargs))

    def __init__(self, ctx: cloup.Context, args: Any) -> None:
        super().__init__(ctx)
        self.args = args

        self.private = False

        self.movie: bool = args.movie
        self.batch: bool = args.batch
        self.video_type: int | None = args.video_type
        self.link: str = args.link

        if self.link:
            parsed = urllib.parse.urlparse(self.link)
            hostname = (parsed.hostname or "").lower()
            if hostname == "myanimelist.net" or hostname.endswith(".myanimelist.net"):
                self.database = "myanimelist"
            elif hostname == "anilist.co" or hostname.endswith(".anilist.co"):
                self.database = "anilist"
            else:
                self.database = (
                    args.database or self.config.get(self, "database", "myanimelist")
                ).lower()
        else:
            self.database = (
                args.database or self.config.get(self, "database", "myanimelist")
            ).lower()

        self.no_plus_info: bool = args.no_plus_info

        self.sub_level: int = args.sub_level

        self.mtl: bool = args.machine_translation
        self.otl: bool = args.original_translation
        self.hardsub: bool = args.hardsub
        self.fansub_langs_only: tuple[str, ...] = tuple(args.fansub_langs_only)
        self.fansub_langs_too: tuple[str, ...] = tuple(args.fansub_langs_too)

        self.primary_group: str = args.primary_group
        self.primary_group_members: tuple[str, ...] = tuple(args.primary_group_members)
        self.secondary_groups: tuple[str, ...] = tuple(args.secondary_groups)

        self.ignore_warnings: bool = args.ignore_warnings
        self.hidden: bool = args.hidden
        self.anonymous: bool = args.anonymous

        self.display_name = ""

        if not self.video_type and not self.auto:
            eprint("Missing video type!\n", fatal=False)
            categories = Tree("[chartreuse2]Available video type:[white /not bold]")
            for x, y in reversed(self.VIDEO_TYPE_MAP.items()):
                categories.add(f"[{y}] [cornflower_blue not bold]{x}[white /not bold]")
            rprint(categories)
            sys.exit(1)

    @property
    def announce_url(self) -> list[str]:
        announces = [
            "https://tracker.nekobt.to/api/tracker/public/announce",
            *as_list(self.config.get(self, "announce_urls") or []),
        ]

        if self.watch_dir:
            if self.config.get(self, "passkey") or self.passkey:
                announces.append(
                    "https://tracker.nekobt.to/api/tracker/{passkey}/announce"
                )
            else:
                wprint("No passkey, the watch-dir torrent won't earn seeding credit.")

        return announces

    @staticmethod
    def _json(resp: Response) -> Any:
        try:
            return resp.json()
        except ValueError:
            body = " ".join((resp.text or "").split())[:300] or "<empty body>"
            raise ValueError(
                f"HTTP {resp.status_code} {resp.reason or ''}, not JSON: {body}"
            ) from None

    @property
    def _auth_cookies(self) -> RequestsCookieJar:
        jar = RequestsCookieJar()
        jar.set("ssid", self.config.get(self, "api_key", ""), domain="nekobt.to")
        return jar

    @property
    def passkey(self) -> str | None:
        if not hasattr(self, "_passkey"):
            self._passkey = self._fetch_passkey()
        return self._passkey

    def _fetch_passkey(self) -> str | None:
        if self.watch_dir:
            try:
                resp = self.session.get(
                    url="https://nekobt.to/api/v1/users/@me",
                    cookies=self._auth_cookies,
                    timeout=30,
                )
                res = self._json(resp)
            except Exception as e:
                eprint(
                    f"Failed to get passkey from {self.cli.name}: {escape(str(e))}",
                    fatal=False,
                )
                return None

            if res.get("error"):
                eprint(res.get("message"), fatal=False)
                return None

            info: dict[str, str] = res.get("data", {})

            if torrent_key := info.get("torrent_key"):
                return torrent_key

        return None

    def prepare(
        self,
        path: Path,
        torrent_path: Path,
        mediainfo: str | list[str] | None,
        snapshots: list[Path],
        note: str | None,
        *_: Any,
        **__: Any,
    ) -> bool:
        description: str = ""
        v_codec: int = 0
        name_plus: list[str] = []
        primary_group_members: list[dict[str, str | list[dict[str, str]]]] = []
        secondary_groups: list[dict[str, Any]] = []

        # a pack folder has no extension: its stem would cut "H.264-GRP" to "H"
        name = path.stem if path.is_file() else path.name
        if path.is_dir():
            if not find(r"(?:S\d+)?E\d+(?:\.)?", name):
                self.batch = True
            files: list[Path] = sorted([*path.glob("*.mkv"), *path.glob("*.mp4")])
            if not files:
                eprint("No video files found in directory!")
                return False
        else:
            files = [path]

        if not (group_name := self.primary_group) and not (
            group_name := self.config.get(self, "group_tag", "")
        ):
            gi = guessit(path.name)
            group_name = gi.get("release_group")

        primary_group_info: Any = self._get_group_info(group_name)
        members_from_primary_group: list[dict[str, Any]] = primary_group_info.get(
            "members", []
        )

        for primary_group_member in self.primary_group_members:
            role = ""
            display_name = ""
            if ";;" in primary_group_member:
                temp = primary_group_member.split(";;")
                display_name = temp[0]
                role = temp[-1]
            else:
                display_name = primary_group_member

            if member := first_or_else(
                [
                    x
                    for x in members_from_primary_group
                    if x["display_name"] == display_name or x["username"] == display_name
                ],
                None,
            ):
                primary_group_members.append(
                    {
                        "id": member["id"],
                        "display_name": member["display_name"],
                        "role": role,
                    }
                )

        if (
            not self.auto
            and not self.primary_group_members
            and not self.anonymous
            and members_from_primary_group
        ):
            options = []
            for member in members_from_primary_group:
                options.append(
                    f"{member['display_name']} [[grey100]{member['id']}[/grey100]]"
                )

            try:
                selected_indices = select_multiple(
                    options,
                    return_indices=True,
                    page_size=10,
                    tick_style="grey100",
                    cursor_style="blue",
                )
            except KeyboardInterrupt:
                selected_indices = []
                wprint("Selection cancelled by user.")

            if selected_indices:
                for num, member in enumerate(members_from_primary_group):
                    if num in selected_indices:
                        role = Prompt.ask(f"Role for {member['display_name']}")
                        primary_group_members.append(
                            {
                                "id": member["id"],
                                "display_name": member["display_name"],
                                "role": role,
                            }
                        )

        for secondary_group in self.secondary_groups:
            secondary_group_name, _sep, role = secondary_group.partition(";;")

            secondary_group_info = self._get_group_info(secondary_group_name)

            if not role and not self.auto:
                role = Prompt.ask(f"Role for {secondary_group_name}")

            secondary_groups.append(
                {
                    "id": secondary_group_info.get("id", ""),
                    "role": role,
                }
            )

        try:
            with Status(f"[bold magenta]Parsing {files[0]}..."):
                mediainfo_data: MediaInfo = MediaInfo.parse(files[0], full=True)
                if not mediainfo_data:
                    eprint("MediaInfo parsing failed.", exit_code=1, fatal=True)
        except KeyboardInterrupt:
            eprint("Mediainfo parse stopped", exit_code=1, fatal=True)

        if video := first_or_else(mediainfo_data.video_tracks, None):
            v_codec = self.VIDEO_CODEC_MAP.get(video.format, 0)

        audios_langs = list(
            dict.fromkeys(
                self.LANG_CONVERT.get(z := str(Language.get(x.language)), z)
                for x in mediainfo_data.audio_tracks
            )
        )
        subtitles_langs = list(
            dict.fromkeys(
                self.LANG_CONVERT.get(z := str(Language.get(x.language)), z)
                for x in mediainfo_data.text_tracks
            )
        )

        if len(subtitles_langs) == 0:
            print("No subtitle detected")
            self.sub_level = -1

        fansub_list: list[str] = []
        if self.fansub_langs_only:
            if "all" in self.fansub_langs_only:
                fansub_list.extend(subtitles_langs)
                subtitles_langs = []
            else:
                fansub_list.extend(
                    x
                    for x in subtitles_langs
                    if is_close_match(x, self.fansub_langs_only)
                )
                subtitles_langs = [
                    x
                    for x in subtitles_langs
                    if not is_close_match(x, self.fansub_langs_only)
                ]
        if self.fansub_langs_too:
            fansub_list.extend(
                x for x in subtitles_langs if is_close_match(x, self.fansub_langs_too)
            )
        fansub_langs = ",".join(dict.fromkeys(fansub_list))

        title, is_movie = extract_name_from_filename(name)

        if is_movie and not self.movie:
            print("Movie detected")
            self.movie = True

        if not self.no_plus_info:
            if self.database in {"myanimelist", "mal"}:
                plus_title, _url = process_mal_info(self.link, name)
                if not plus_title:
                    plus_title, _url = process_anilist_info(self.link, name)
            else:  # anilist
                plus_title, _url = process_anilist_info(self.link, name)
                if not plus_title:
                    plus_title, _url = process_mal_info(self.link, name)

            if plus_title:
                name_plus.append(plus_title)

            if len(subtitles_langs) > 1:
                name_plus.append("Multi-Subs")

        if note:
            description = f">{note}\n\n<br><hr><br>\n"

        if not self.anonymous and (advert := self.config.get(self, "advert", "")):
            description += f"{advert}\n<br><hr><br>\n"

        uploader = ImgUploader(self, anonymous=self.anonymous)
        if images := uploader.upload(snapshots):
            cols = min(self.config.get(self, "snapshot_columns", 3), len(images))
            if cols > 0:
                for i, image in enumerate(images, start=1):
                    if image:
                        description += f"| [![]({image})]({image}) "
                        if i == min(cols, len(images)):
                            description += f"|\n{'|---' * cols}|\n"
                        elif i % cols == 0:
                            description += "|\n"

        if self.auto and not self.video_type:
            for pattern, vtype in self._VIDEO_TYPE_PATTERNS:
                if re.search(pattern, str(path), flags=re.I):
                    self.video_type = vtype
                    break

        self.display_name = self._format_display_name(name, name_plus, group_name)

        self.data = {
            "torrent": base64.b64encode(public_torrent_bytes(torrent_path)).decode(),
            "title": self.display_name,
            "movie": self.movie,
            "batch": self.batch,
            "category": "1",  # TODO: for now only one category
            "video_codec": v_codec,
            "hidden": self.hidden,
            "video_type": self.video_type,
            "level": self.sub_level,
            "mtl": self.mtl,
            "otl": self.otl,
            "hardsub": self.hardsub,
            "anonymous": self.anonymous,
            "primary_group": {
                "id": primary_group_info.get("id"),
                "members": [] if self.anonymous else primary_group_members,
            },
            "secondary_groups": secondary_groups,
            "audio_langs": ",".join(audios_langs).lower(),
            "sub_langs": ",".join(subtitles_langs).lower(),
            "fansub_langs": fansub_langs,
            "description": description,
            "mediainfo": mediainfo,
            "ignore_warnings": self.ignore_warnings,
        }

        return True

    def upload(
        self,
        path: Path,  # noqa: ARG002
        torrent_path: Path,  # noqa: ARG002
        mediainfo: str | list[str] | None,  # noqa: ARG002
        snapshots: list[Path],  # noqa: ARG002
        note: str | None,  # noqa: ARG002
        *_: Any,
        **__: Any,
    ) -> bool:
        try:
            resp = self.session.post(
                url="https://nekobt.to/api/v1/upload",
                cookies=self._auth_cookies,
                json=self.data,
                timeout=60,
            )
            res = self._json(resp)
        except Exception as e:
            eprint(f"Failed to upload to {self.cli.name}: {escape(str(e))}", fatal=False)
            return False

        if warns := res.get("warns", []):
            for warn in warns:
                wprint(f"Warning from {self.cli.name}: {warn}")

        if fails := res.get("fails", []):
            for fail in fails:
                eprint(f"Fail from {self.cli.name}: {fail}", fatal=False)

        if res.get("error"):
            eprint(res.get("message"), fatal=False)
            return False

        info = res.get("data", {})

        if site_id := info.get("id"):
            site_url = f"https://nekobt.to/torrents/{site_id}"
            download_url = f"https://nekobt.to/api/v1/torrents/{site_id}/download"
            print(
                f"Link: {site_url}",
                True,
            )
            if self.telegram:
                self._send_telegram_notification(
                    self.display_name,
                    site_url,
                    download_url,
                )

        return True

    def _send_telegram_notification(
        self, name: str, site_url: str, download_url: str
    ) -> None:
        message = (
            f"\n<b>{html.escape(name)}</b>\n\n"
            "- <b>Link</b>: "
            f'<a href="{html.escape(site_url)}">View site</a> | '
            f'<a href="{html.escape(download_url)}">Torrent file</a>'
        )
        send_telegram_message(self, message)

    def _get_group_info(
        self, grp_name: str | None = None, grp_id: str | int | None = None
    ) -> Any:
        if not grp_name and not grp_id:
            return {}

        if grp_name:
            try:
                res = self._json(
                    self.session.get(
                        "https://nekobt.to/api/v1/groups/search",
                        params={"order": "asc", "limit": "5", "query": grp_name},
                        timeout=30,
                    )
                )
            except Exception as e:
                eprint(
                    f"Failed to search group on {self.cli.name}: {escape(str(e))}",
                    fatal=False,
                )
                return {}

            if res.get("error"):
                eprint(escape(str(res.get("message") or "Unknown error")), fatal=False)
                return {}

            if group := first_or_else(res.get("data", {}).get("results", []), {}):
                grp_id = group.get("id")
                print(f"Detected group: {group.get('display_name')} [{grp_id}]")

        if not grp_id:
            return {}

        try:
            res = self._json(
                self.session.get(f"https://nekobt.to/api/v1/groups/{grp_id}", timeout=30)
            )
        except Exception as e:
            eprint(
                f"Failed to get group info from {self.cli.name}: {escape(str(e))}",
                fatal=False,
            )
            return {}

        if res.get("error"):
            eprint(escape(str(res.get("message") or "Unknown error")), fatal=False)
            return {}

        return res.get("data", {})

    def _format_display_name(
        self, name: str, name_plus: list[str], group_name: str | None
    ) -> str:
        final_name: str = name.replace(".", " ")
        if channel := find(r"[A-Z]{3}[2|5|7] [0|1]", final_name):
            final_name = final_name.replace(channel, channel.replace(" ", "."))
        if codec := find(r"H 26[4|5]", final_name):
            final_name = final_name.replace(codec, codec.replace(" ", "."))

        if group_name and self.config.get(self, "group_at_start", False):
            final_name = re.sub(rf"-?{re.escape(group_name)}$", "", final_name)
            final_name = f"[{group_name}] " + final_name

        return f"{final_name} ({', '.join(name_plus)})" if name_plus else final_name
