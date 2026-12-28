from __future__ import annotations

import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import cloup
from pymediainfo import MediaInfo
from pyotp import TOTP
from rich.markup import escape
from rich.prompt import Prompt

from pptu.uploaders import Uploader
from pptu.utils.collections import first_or_else
from pptu.utils.image import ImgUploader
from pptu.utils.imdb import imdb_data, imdb_search
from pptu.utils.log import eprint, print, wprint
from pptu.utils.regex import find
from pptu.utils.xml import load_html

if TYPE_CHECKING:
    from pathlib import Path


class PassThePopcorn(Uploader):
    source: str = "PTP"
    all_files: bool = True

    # TODO: Some of these have potential for false positives if they're in the movie name
    EDITION_MAP: dict = {
        r"\.DC\.": "Director's Cut",
        r"(?i)\.extended\.": "Extended Edition",
        r"\.TC\.": "Theatrical Cut",
        r"(?i)\.theatrical\.": "Theatrical Cut",
        r"(?i)\.uncut\.": "Uncut",
        r"(?i)\.unrated\.": "Unrated",
        r"Hi10P": "10-bit",
        r"DTS[\.-]?X": "DTS:X",
        r"\.(?:Atmos|DDPA|TrueHDA)\.": "Dolby Atmos",
        r"\.(?:DV|DoVi)\.": "Dolby Vision",
        r"\.DUAL\.": "Dual Audio",
        r"\.DUBBED\.": "English Dub",
        r"(?i)\.extras\.": "Extras",
        r"\bHDR": "HDR10",
        r"(?i)\bHDR10(?:\+|P(?:lus)?)\b": "HDR10+",
        r"(?i)\.remux\.": "Remux",
        r"(?i)\.Hybrid\.": "Hybrid",
    }

    @staticmethod
    @cloup.command(
        name="PassThePopcorn",
        aliases=["PTP"],
        short_help="https://passthepopcorn.me/",
        help=__doc__,
    )
    @cloup.option(
        "--type",
        type=cloup.Choice(
            [
                "Feature Film",
                "Short Film",
                "Miniseries",
                "Stand-up Comedy",
                "Live Performance",
                "Movie Collection",
            ]
        ),
        default=None,
        help="Content type.",
    )
    @cloup.pass_context
    def cli(ctx: cloup.Context, /, **kwargs: Any) -> PassThePopcorn:
        return PassThePopcorn(ctx, SimpleNamespace(**kwargs))

    def __init__(self, ctx: cloup.Context, args: Any) -> None:
        super().__init__(ctx)

        self.type = args.type

        self.anti_csrf_token: str | None = None

    @property
    def announce_url(self) -> str:
        return "http://please.passthepopcorn.me:2710/{passkey}/announce"  # HTTPS tracker cert is expired

    @property
    def passkey(self) -> str | None:
        if res := self.session.get("https://passthepopcorn.me/upload.php").text:
            soup = load_html(res)
            if not (el := soup.select_one("input[value$='/announce']")):
                return None
            return el.attrs["value"].split("/")[-2]
        return None

    def login(self, *, args: Any = None) -> bool:
        r = self.session.get(
            "https://passthepopcorn.me/user.php?action=edit", allow_redirects=False
        )
        if r.status_code == 200:
            return True

        wprint("Cookies missing or expired, logging in...")

        if not (username := self.config.get(self, "username")):
            eprint("No username specified in config, cannot log in.")
            return False

        if not (password := self.config.get(self, "password")):
            eprint("No password specified in config, cannot log in.")
            return False

        if not (passkey := self.config.get(self, "passkey")):
            eprint("No passkey specified in config, cannot log in.")
            return False

        totp_secret = self.config.get(self, "totp_secret")

        res = self.session.post(
            url="https://passthepopcorn.me/ajax.php",
            params={
                "action": "login",
            },
            data={
                "Popcron": "",
                "username": username,
                "password": password,
                "passkey": passkey,
                "WhatsYourSecret": "Hacker! Do you really have nothing better to do than this?",
                "keeplogged": "1",
                **(
                    {
                        "TfaType": "normal",
                        "TfaCode": TOTP(totp_secret).now(),
                    }
                    if totp_secret
                    else {}
                ),
            },
        ).json()

        if res["Result"] == "TfaRequired":
            if args and args.auto:
                eprint("No TOTP secret specified in config")
                return False
            tfa_code = Prompt.ask("Enter 2FA code")
            res = self.session.post(
                url="https://passthepopcorn.me/ajax.php",
                params={
                    "action": "login",
                },
                data={
                    "Popcron": "",
                    "username": username,
                    "password": password,
                    "passkey": passkey,
                    "WhatsYourSecret": "Hacker! Do you really have nothing better to do than this?",
                    "keeplogged": "1",
                    "TfaType": "normal",
                    "TfaCode": tfa_code,
                },
            ).json()

        if res["Result"] != "Ok":
            eprint(f"Login failed: [cyan]{res['Result']}[/]")
            return False

        self.anti_csrf_token = res["AntiCsrfToken"]
        return True

    def prepare(
        self,
        path: Path,
        torrent_path: Path,  # noqa: ARG002
        mediainfo: str | list[str] | None,
        snapshots: list[Path],
        note: str | None,
        *_: Any,
        **__: Any,
    ) -> bool:
        imdb_url = None
        try:
            if (m := re.search(r"(.+?)\.S\d+(?:E\d+|\.)", path.name)) or (
                m := re.search(r"(.+?\.\d{4})\.", path.name)
            ):
                title = re.sub(r" (\d{4})$", r" (\1)", m.group(1).replace(".", " "))
                print(f"Detected title: [bold cyan]{title}[/]")
                if (imdb_results := imdb_search(title)) and (
                    imdb_result_first := first_or_else(imdb_results, {})
                ):
                    imdb_url = (
                        f"https://www.imdb.com/title/{imdb_result_first.get('id')}/"
                    )
            else:
                wprint("Unable to extract title from filename.")
        except Exception as e:
            wprint(f"IMDb got error {str(e)}")
        if not imdb_url:
            if self.auto:
                eprint("Unable to get IMDb URL")
                return False
            imdb_url = Prompt.ask("Enter IMDb URL")

        if not imdb_url:
            eprint("No IMDb URL provided")
            return False

        if not (imdb_id := find(r"tt(\d+)", imdb_url)):
            eprint("Invalid IMDb URL")
            return False

        imdb_movie_data = imdb_data(imdb_id)

        title_data = imdb_movie_data.get("originalTitleText", {}) or imdb_movie_data.get(
            "titleText", {}
        )
        year_data = imdb_movie_data.get("releaseYear", {})
        image_data = imdb_movie_data.get("primaryImage", {})
        geners_data = imdb_movie_data.get("interests", {}).get("edges", [])
        geners = ", ".join(
            [
                z.get("primaryText", {}).get("text")
                for x in geners_data
                if (z := x.get("node"))
                and z.get("secondaryText", {}).get("text") == "Genre"
            ]
        )

        title = title_data.get("text")
        if not title:
            if self.auto:
                eprint("Unable to get movie title from IMDb")
                return False
            wprint("Unable to get movie title from IMDb")
            title = Prompt.ask("Movie title")
        year = year_data.get("year")
        if not year:
            if self.auto:
                eprint("Unable to get movie year from IMDb")
                return False
            wprint("Unable to get movie year from IMDb")
            year = Prompt.ask("Movie year")

        print(f"IMDb: [cyan][bold]{title}[/] [not bold]({year})[/][/]")

        self.groupid = None
        torrent_info_res = self.session.get(
            url="https://passthepopcorn.me/ajax.php",
            params={
                "action": "torrent_info",
                "imdb": imdb_url,
                "fast": "1",
            },
        ).json()
        if (
            not isinstance(torrent_info_res, list)
            or not torrent_info_res
            or not isinstance(torrent_info_res[0], dict)
        ):
            eprint("Failed to get torrent info from PassThePopcorn.")
            return False
        torrent_info = torrent_info_res[0]

        print("Info to ptp:")
        for key, value in torrent_info.items():
            print(f"{key}: [cyan][bold]{value}[/]")
        self.groupid = torrent_info.get("groupid")

        r = self.session.get(
            "https://passthepopcorn.me/upload.php", params={"groupid": self.groupid}
        )

        if not self.anti_csrf_token:
            soup = load_html(r.text)
            if not (el := soup.select_one("[name=AntiCsrfToken]")):
                eprint("Failed to extract CSRF token.")
                return False
            self.anti_csrf_token = el.attrs["value"]

        if path.is_dir():
            files = sorted([*path.glob("*.mkv"), *path.glob("*.mp4")])
            if not files:
                eprint("No video files found in directory!")
                return False
            file = files[0]
        else:
            file = path
        mediainfo_obj = MediaInfo.parse(file)
        no_eng_subs = all(
            not (x.language or "").startswith("en") for x in mediainfo_obj.audio_tracks
        ) and all(
            not (x.language or "").startswith("en") for x in mediainfo_obj.text_tracks
        )
        any_sub = any(x for x in mediainfo_obj.text_tracks)

        uploader = ImgUploader(self)
        snapshot_urls = uploader.upload(snapshots)

        desc = ""
        if not self.type:
            if re.search(r"\.S\d+\.", str(path)):
                print("Detected series")
                type_ = "Miniseries"
                if isinstance(mediainfo, list):
                    for i in range(len(mediainfo)):
                        snap_url = snapshot_urls[i] if i < len(snapshot_urls) else ""
                        desc += f"[mi]\n{mediainfo[i]}\n[/mi]\n{snap_url}\n\n"
            else:
                # TODO: Detect other types
                print("Detected movie")
                type_ = "Feature Film"
                mi = (
                    mediainfo[0]
                    if isinstance(mediainfo, list) and mediainfo
                    else mediainfo
                )
                desc = "[mi]\n{mediainfo}\n[/mi]\n{snapshots}".format(
                    mediainfo=mi,
                    snapshots="\n".join(snapshot_urls),
                )
        else:
            print(f"Selected type: {self.type}")
            type_ = self.type
            if type_ in ("Movie Collection", "Miniseries"):
                if isinstance(mediainfo, list):
                    for i in range(len(mediainfo)):
                        snap_url = snapshot_urls[i] if i < len(snapshot_urls) else ""
                        desc += f"[mi]\n{mediainfo[i]}\n[/mi]\n{snap_url}\n\n"
            else:
                mi = (
                    mediainfo[0]
                    if isinstance(mediainfo, list) and mediainfo
                    else mediainfo
                )
                desc = "[mi]\n{mediainfo}\n[/mi]\n{snapshots}".format(
                    mediainfo=mi,
                    snapshots="\n".join(snapshot_urls),
                )

        if note:
            desc = f"[quote]{note}[/quote]\n{desc}"
        desc = desc.strip()

        if re.search(r"\b(?:b[dr]-?rip|blu-?ray)\b", str(path), flags=re.I):
            source = "Blu-ray"
        elif re.search(r"\bhd-?dvd\b", str(path), flags=re.I):
            source = "HD-DVD"
        elif re.search(r"\bdvd(?:rip)?\b", str(path), flags=re.I):
            source = "DVD"
        elif re.search(r"\bweb-?(?:dl|rip)?\b", str(path), flags=re.I):
            source = "WEB"
        elif re.search(r"\bhdtv\b", str(path), flags=re.I):
            source = "HDTV"
        elif re.search(r"\bpdtv\b|\.ts$", str(path), flags=re.I):
            source = "TV"
        elif re.search(r"\bvhs(?:rip)?\b", str(path), flags=re.I):
            source = "VHS"
        else:
            source = "Other"

        print(f"Detected source: [bold cyan]{source}[/]")

        tag = (path.name if path.is_dir() else path.stem).split("-")[-1]

        remaster_title = " / ".join(
            [v for k, v in self.EDITION_MAP.items() if re.search(k, str(path))]
        )

        self.data = {
            "AntiCsrfToken": self.anti_csrf_token,
            "type": type_,
            "imdb": imdb_url,
            "image": image_data.get("url"),
            "remaster_title": remaster_title,
            "remaster": "on" if remaster_title else "off",
            "remaster_year": "",
            **(
                {"internalrip": "on"}
                if tag in self.config.get(self, "personal_rip_tags", [])
                else {}
            ),
            "source": source,
            "other_source": "",
            "codec": "* Auto-detect",
            "container": "* Auto-detect",
            "resolution": "* Auto-detect",
            "tags": geners,
            "other_resolution_width": "",
            "other_resolution_height": "",
            "release_desc": desc,
            "subtitles[]": "" if any_sub else "44",
            "nfo_text": "",
            "trumpable[]": [14] if no_eng_subs else [],
            "uploadtoken": "",
            **torrent_info,
        }

        return True

    def upload(
        self,
        path: Path,  # noqa: ARG002
        torrent_path: Path,
        mediainfo: str | list[str] | None,  # noqa: ARG002
        snapshots: list[Path],  # noqa: ARG002
        note: str | None,  # noqa: ARG002
        *_: Any,
        **__: Any,
    ) -> bool:
        with torrent_path.open("rb") as torrent_file:
            r = self.session.post(
                url="https://passthepopcorn.me/upload.php",
                params={
                    "groupid": self.groupid,
                },
                data=self.data,
                files={
                    "file_input": (
                        torrent_path.name,
                        torrent_file,
                        "application/x-bittorrent",
                    )
                },
            )
        soup = load_html(str(r.text))
        if error := soup.select_one(".alert--error"):
            eprint(escape(error.get_text()))
            return False

        return True
