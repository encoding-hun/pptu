from __future__ import annotations

import contextlib
import re
import unicodedata
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cloup
import niquests
import orjson
from guessit import guessit
from langcodes import Language
from pymediainfo import MediaInfo
from pyotp import TOTP
from rich.prompt import Prompt
from rich.status import Status

from pptu.uploaders import Uploader
from pptu.utils.collections import first, first_or_else, first_or_none
from pptu.utils.image import ImgUploader, generate_thumbnails
from pptu.utils.imdb import imdb_search
from pptu.utils.log import eprint, print, wprint
from pptu.utils.regex import find
from pptu.utils.xml import load_html


class nCore(Uploader):
    source = "ncore.pro"
    exclude_exts = ("ffindex", "jpg", "png", "torrent", "txt")
    min_snapshots: int = 3
    snapshots_plus: int = 3

    @staticmethod
    @cloup.command(
        name="nCore",
        aliases=["nC"],
        short_help="https://ncore.pro/",
        help=__doc__,
    )
    @cloup.option(
        "-an",
        "--anonymous-upload",
        is_flag=True,
        default=False,
        help="Upload torrent as anonymous.",
    )
    @cloup.option(
        "-ri",
        "--request-id",
        type=str,
        default=None,
        help="Request ID to fulfill a request.",
    )
    @cloup.pass_context
    def cli(ctx: cloup.Context, /, **kwargs: Any) -> nCore:
        return nCore(ctx, SimpleNamespace(**kwargs))

    def __init__(self, ctx: cloup.Context, args: Any) -> None:
        super().__init__(ctx)

        self.anonymous_upload: bool = args.anonymous_upload or self.config.get(
            self, "anonymous_upload", False
        )
        self.request_id: str = args.request_id

        self.nfo_file: Path | None = None

    @property
    def announce_url(self) -> list[str]:
        return [
            "https://t.ncore.sh:2810/{passkey}/announce",
            "https://t.ncore.pro:2810/{passkey}/announce",
        ]

    @property
    def passkey(self) -> str | None:
        if (res := self.session.get("https://ncore.pro/torrents.php").text) and (
            m := find(
                r'<link rel="alternate" href="/rss.php\?key=([a-f0-9]+)" title', res
            )
        ):
            return m
        return None

    def login(self, *, args: Any = None) -> bool:
        if args and not args.disable_snapshots and self.config.get(self, "snapshots"):
            # set snapshots number from config
            self.min_snapshots += self.config.get(
                self, "snapshot_columns", 2
            ) * self.config.get(self, "snapshot_rows", 3)

        r = self.session.get("https://ncore.pro/")
        if "login.php" not in str(r.url):
            return True

        wprint("Cookies missing or expired, logging in...")

        if not (username := self.config.get(self, "username")):
            eprint("No username specified in config, cannot log in.")
            return False

        if not (password := self.config.get(self, "password")):
            eprint("No password specified in config, cannot log in.")
            return False

        print("Logging in")

        tfa_code = ""
        if totp_secret := self.config.get(self, "totp_secret"):
            tfa_code = TOTP(totp_secret).now()

        r = self.session.post(
            url="https://ncore.pro/login.php?2fa",
            data={
                "set_lang": "hu",
                "submitted": "1",
                "nev": username,
                "pass": password,
                "2factor": tfa_code,
                "ne_leptessen_ki": "1",
            },
        )
        r.raise_for_status()

        if "login.php" in str(r.url):
            if args and args.auto:
                eprint("No TOTP secret specified in config")
                return False
            tfa_code = Prompt.ask("Enter 2FA code")
            r = self.session.post(
                url="https://ncore.pro/login.php?2fa",
                data={
                    "set_lang": "hu",
                    "submitted": "1",
                    "nev": username,
                    "pass": password,
                    "2factor": tfa_code,
                    "ne_leptessen_ki": "1",
                },
            )
            r.raise_for_status()

        r = self.session.get("https://ncore.pro/")
        if "login.php" in str(r.url):
            eprint("Failed to login.")
            return False

        return True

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
        type_: str = ""
        urls: list[str] = []
        self.database_urls: list[str] = []
        imdb_id: str | None = None
        release_name: str = path.stem if path.is_file() else path.name
        gi = guessit(path.name)
        self.client = niquests.Session(
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/119.0"
            },
            retries=5,
            proxies={"all": self.proxy} if self.proxy else None,
            disable_http3=True,
        )

        typ = ""
        if (
            re.search(r"\.S\d+(E\d+|\.Special)+\.", str(path))
            or gi.get("type") == "episode"
        ):
            typ = "episode"
            type_ = "ser"
        elif re.search(r"\.S\d+\.", str(path)) or gi.get("type") == "season":
            typ = "season"
            type_ = "ser"
        else:
            typ = "movie"
            type_ = ""

        print(f"Detected: [bold cyan]{typ}[/]")

        if path.is_dir():
            self.nfo_file = first_or_none(sorted([*path.glob("*.nfo")]))
            if self.nfo_file:
                urls = self._extract_nfo_urls(
                    Path(self.nfo_file).read_text(encoding="CP437", errors="ignore")
                )
                imdb_id = None
                imdb_url = next((x for x in urls if "imdb.com" in x), None)
                if imdb_url:
                    imdb_id = find(r"title/tt(\d+)", imdb_url)
            else:
                self.nfo_file = torrent_path.parent / f"{release_name}.nfo"
                text = (
                    "\n\n".join(mediainfo)
                    if isinstance(mediainfo, list)
                    else mediainfo or ""
                )
                text = unicodedata.normalize("NFKD", text)
                self.nfo_file.write_text(
                    "".join(c for c in text if not unicodedata.combining(c)),
                    encoding="ascii",
                    errors="replace",
                )

        if not imdb_id and (
            (m := find(r"(.+?)\.S\d+(?:E\d+|\.)", path.name))
            or (m := find(r"(.+?\.\d{4})\.", path.name))
        ):
            title = re.sub(r" (\d{4})$", r" (\1)", m.replace(".", " "))
            if (imdb_results := imdb_search(title)) and (
                imdb_result_first := first_or_else(imdb_results, {})
            ):
                imdb_id = imdb_result_first.get("id")

        if not imdb_id:
            if self.auto:
                eprint("Unable to determine IMDb ID")
                return False
            imdb_id = Prompt.ask("Enter IMDb ID: ")
            if not imdb_id:
                eprint("No IMDb ID specified")
                return False

        if imdb_id and "tt" not in imdb_id:
            imdb_id = f"tt{imdb_id}"

        print(f"IMDb ID: [bold cyan]{imdb_id}[/]")

        self.imdb_ajax_data = self.session.get(
            url="https://ncore.pro/ajax.php",
            params={"action": "imdb_movie", "imdb_movie": imdb_id.lstrip("tT")},
        ).text

        if path.is_dir():
            files = sorted([*path.glob("*.mkv"), *path.glob("*.mp4")])
            if not files:
                eprint("No video files found in directory!")
                return False
            file = files[0]
        else:
            file = path

        with Status("[bold magenta]Parsing for info scraping..."):
            m_info_temp: str = MediaInfo.parse(file, output="JSON", full=True)
            if m_info_temp:
                mediainfo_: dict = orjson.loads(m_info_temp)["media"]["track"]
            else:
                eprint("MediaInfo parsing failed.")
                return False

        video = first_or_none(x for x in mediainfo_ if x["@type"] == "Video")
        if size := (gi.get("screen_size") or video and video.get("Height")):
            type_ = ("xvid" if int(str(size).strip("ip")) < 720 else "hd") + type_
        else:
            print("Unable to determine video resolution.")
            return False
        print(f"Type: [bold cyan]{type_}[/]")

        audios = (x for x in mediainfo_ if x["@type"] == "Audio")
        for num, audio in enumerate(audios, 1):
            lang = audio.get("Language")
            if not lang:
                eprint(f"Unable to determine {num} audio language.", exit_code=0)
                continue
            lang = Language.get(lang)
            if not lang.language:
                eprint("Primary audio track has no language set.")
            if "hu" in str(lang).lower():
                type_ += "_hun"
                break

        thumbnails_str: str = ""

        if snapshots and snapshots[0:-3]:
            uploader = ImgUploader(self)
            thumbnails_str += "[spoiler=Screenshots][center]"
            snapshot_urls = []
            for snap in uploader.upload(snapshots[0:-3]):
                snapshot_urls.append(snap)

            thumbnail_row_width = min(
                660, self.config.get(self, "snapshot_row_width", 660)
            )
            cols = self.config.get(self, "snapshot_columns", 3)
            thumbnail_width = thumbnail_row_width / cols
            thumbnail_urls = []
            thumbnails = generate_thumbnails(
                snapshots[0:-3], width=thumbnail_width, file_type="jpg"
            )
            for thumb in uploader.upload(thumbnails):
                thumbnail_urls.append(thumb)

            for i, (snap, thumb) in enumerate(
                zip(snapshot_urls, thumbnail_urls, strict=False), start=1
            ):
                thumbnails_str += f"[url={snap}][img]{thumb}[/img][/url]"
                if i % cols == 0:
                    thumbnails_str += "\n"
            thumbnails_str += "\n[i] (Kattints a képekre a teljes felbontásban való megtekintéshez.)[/i][/center][/spoiler]"

        description = f"{thumbnails_str or ''}"
        hun_name: str = ""
        year: str = ""
        database: str = ""
        if note:
            description = f"[quote]{note}[/quote]\n\n{description}"
        if config := self.config.get(self, "description"):
            if config == "mafab" or config is True:
                mafab: dict[str, Any] = self._mafab_scraper(imdb_id, gi, urls)
                if (link := mafab.get("link", "")) and (info := mafab.get("info")):
                    description = f"[url={link}]Mafab.hu[/url]: {info}\n\n{description}"
                    database = str(link)
                hun_name = str(mafab.get("name", ""))
                year = str(mafab.get("year", ""))
            if config == "port" or (config is True and "Mafab.hu" not in description):
                port: dict[str, Any] = self._port_scraper(imdb_id, gi, urls)
                if (link := port.get("link")) and (info := port.get("info")):
                    description = f"[url={link}]PORT.hu[/url]: {info}\n\n{description}"
                    database = str(link)
                hun_name = str(port.get("name", ""))
                year = str(port.get("year", ""))
        description = description.strip()

        # if name is too long, put it in the description
        if len(release_name) > 84:
            description = f"[center][highlight][size=10pt]{release_name}[/size][/highlight][/center]\n\n\n{description}"

        en_title = self._ajax_parser("movie_angol_cim")
        hun_title = self._ajax_parser("movie_magyar_cim") or hun_name

        self.data = {
            "getUnique": self._get_unique,
            "eredeti": "igen",
            "infobar_site": "imdb",
            "tipus": type_,
            "torrent_nev": release_name,
            "szoveg": description,
            "imdb_id": imdb_id,
            "film_adatbazis": self._link_shortener(
                next(x for x in self.database_urls + [""] if "imdb.com" not in x)
                or database
            ),
            "infobar_picture": self._ajax_parser("movie_picture"),
            "infobar_rank": self._ajax_parser("movie_rank"),
            "infobar_genres": self._ajax_parser("movie_genres"),
            "megjelent": self._ajax_parser("movie_megjelenes_eve") or year,
            "orszag": self._ajax_parser("movie_orszag"),
            "hossz": self._ajax_parser("movie_hossz"),
            "film_magyar_cim": hun_title if en_title != hun_title else "",
            "film_angol_cim": en_title,
            "film_idegen_cim": hun_title if en_title and en_title != hun_title else "",
            "rendezo": self._ajax_parser("movie_rendezo"),
            "szereplok": self._ajax_parser("movie_szereplok"),
            "szezon": "",
            "epizod_szamok": "",
            "keresre": "nem",
            **({"keres_kodja": self.request_id} if self.request_id else {}),
            "anonymous": self.anonymous_upload,
            "elrejt": "nem",
            "mindent_tud1": "szabalyzat",
            "mindent_tud3": "seedeles",
        }

        return True

    def upload(
        self,
        path: Path,  # noqa: ARG002
        torrent_path: Path,
        mediainfo: str | list[str] | None,  # noqa: ARG002
        snapshots: list[Path],
        note: str | None,  # noqa: ARG002
        *_: Any,
        **__: Any,
    ) -> bool:
        if len(snapshots) < 3:
            eprint("At least 3 snapshots are required for nCore.")
            return False
        with contextlib.ExitStack() as stack:
            files: dict[str, Any] = {
                "torrent_fajl": (
                    torrent_path.name,
                    stack.enter_context(torrent_path.open("rb")),
                    "application/x-bittorrent",
                ),
                "kep1": (
                    snapshots[-3].name,
                    stack.enter_context(snapshots[-3].open("rb")),
                    f"image/{snapshots[-3].suffix.lstrip('.')}",
                ),
                "kep2": (
                    snapshots[-2].name,
                    stack.enter_context(snapshots[-2].open("rb")),
                    f"image/{snapshots[-2].suffix.lstrip('.')}",
                ),
                "kep3": (
                    snapshots[-1].name,
                    stack.enter_context(snapshots[-1].open("rb")),
                    f"image/{snapshots[-1].suffix.lstrip('.')}",
                ),
            }
            if self.nfo_file:
                files["nfo_fajl"] = (
                    self.nfo_file.name,
                    stack.enter_context(self.nfo_file.open("rb")),
                    "application/octet-stream",
                )

            r = self.session.post(
                url="https://ncore.pro/upload.php",
                files=files,
                data=self.data,
            )

        res_text = r.text or ""
        res_url = str(r.url or "")
        if "A feltöltött torrent már létezik" in res_text:
            wprint("Torrent already exists.")
            return False
        elif "upload.php" in res_url:
            return False

        print(
            f"nCore link: {res_url.replace('/torrents.php?action=details&id=', '/t/')}",
            True,
        )

        return True

    @property
    def _get_unique(self) -> str:
        """
        This method sends a GET request to https://ncore.pro/ and extracts a unique ID from the response.
        The ID is returned as a string.
        """
        data = self.session.get(url="https://ncore.pro/").text or ""
        unique_id = find(
            r'<a href="exit.php\?q=(.*)" id="menu_11" class="menu_link">', data
        )

        return unique_id or ""

    def _link_shortener(self, url: str | None) -> str | None:
        if not url:
            return url

        url = url.replace("www.", "").replace("http://", "https://")

        if not url.startswith("https://"):
            url = f"https://{url}"

        if "imdb.com" in url:
            return re.sub(r"(.+tt\d+)(.+)?", r"\1", url)

        if "port.hu" in url:
            return re.sub(r"(film/tv/)(.+?)(/)", r"\1x\3", url)

        if "mafab.hu" in url:
            return re.sub(r"(/movies/)(.+?)(-[\d]+)(.+)?", r"\1x\3", url)

        return url

    def _ajax_parser(self, value: str) -> str:
        """Parses the AJAX data for a given value."""
        m = find(rf'id="{value}" value="(.*)">', self.imdb_ajax_data or "")

        return m if m else ""

    def _extract_nfo_urls(self, nfo: str) -> list[str]:
        """
        Extracts URLs from an NFO file and returns a list of URLs that belong to specific databases.
        """
        urls: list[str] = re.findall(r"https?://[^ ░▒▓█▄▌▐─│\n]+", nfo)
        self.database_urls = [
            x
            for x in urls
            if any(
                database in x
                for database in {
                    "imdb.com",
                    "tvmaze.com",
                    "thetvdb.com",
                    "port.hu",
                    "rottentomatoes.com",
                    "myanimelist.net",
                    "netflix.com",
                    "mafab.hu",
                }
            )
        ]

        return self.database_urls

    def _mafab_scraper(
        self, imdb: str, gi: dict, urls: list
    ) -> dict[str, str | list[str]]:
        """
        If NFO contains a Mafab link, it returns that. Otherwise, it tries to find the movie on Mafab.hu and returns the link.
        """
        urls.append("")
        mafab_link = first_or_none(x for x in urls if "mafab.hu" in x) or ""
        from_sec: bool = bool(mafab_link)
        data = {}

        if not mafab_link and (title := gi.get("title", "")):
            try:
                mafab_site = self.client.get(
                    url="https://www.mafab.hu/js/autocomplete.php",
                    params={"v": "20", "term": title.replace(" ", "+")},
                    headers={
                        "X-Requested-With": "XMLHttpRequest",
                    },
                ).json()
                for x in mafab_site:
                    if (
                        x["cat"] == "movie"
                        and (site := self.client.get(x["id"]).text)
                        and str(imdb) in site
                    ):
                        mafab_link = x["id"]
                        data = self._mafab_data_scraper(site, mafab_link) or {}
                        break
            except Exception as e:
                wprint(f"error: {e}.")

        if not mafab_link:
            wprint("Mafab.hu scraping failed.")
            if not self.auto:
                mafab_link = Prompt.ask("Mafab.hu link")
            from_sec = True
        else:
            print(f"Mafab.hu link: {mafab_link}", True)
        if mafab_link and from_sec:
            data = (
                self._mafab_data_scraper(self.client.get(mafab_link).text, mafab_link)
                or {}
            )

        return {"link": mafab_link, **data}

    def _port_scraper(
        self, imdb: str, gi: dict, urls: list
    ) -> dict[str, str | list[str]]:
        """
        If NFO contains a Port link, it returns that. Otherwise, it tries to find the movie on Port.hu and returns the link.
        """
        urls.append("")
        port_link = (
            first_or_none(x for x in urls if "port.hu" in x and "/-/" not in x) or ""
        )
        from_sec: bool = bool(port_link)
        data = {}

        if not port_link and (title := gi.get("title", "")):
            try:
                port_site: dict = self.client.get(
                    url="https://port.hu/search/suggest-list",
                    params={"q": title.replace(" ", "+")},
                    timeout=30,
                ).json()
                for x in port_site:
                    if (
                        site := self.client.get(
                            "https://port.hu" + x["url"], timeout=30
                        ).text
                    ) and str(imdb) in site:
                        port_link = "https://port.hu" + x["url"]
                        data = self._port_data_scraper(site) or {}
                        temp = x.get("subtitle", "").split(",")
                        data["genre"] = (temp[0] or "").split(" ")
                        data["year"] = temp[-1]
                        break
            except Exception as e:
                wprint(f"{e}.")

        if not port_link:
            wprint("PORT.hu scraping failed.")
            if not self.auto:
                port_link = Prompt.ask("PORT.hu link")
            from_sec = True
        else:
            print(f"PORT.hu link: {port_link}", True)
        if port_link and from_sec:
            port_text = self.client.get(port_link, timeout=30).text
            data = self._port_data_scraper(port_text) or {}

        return {"link": port_link, **data}

    def _mafab_data_scraper(self, site: str, link: str) -> dict[str, str]:
        """
        Extracts the description of a movie from Mafab.hu.
        """
        return_data = {}

        soup = load_html(site)
        name = soup.find("meta", itemprop="name")
        if name and (name_ := find(r'<meta content="(.*)" itemprop="name"/>', str(name))):
            return_data["name"] = name_.strip()
        info = soup.find("div", class_="biobox_full_0") or soup.find(
            "div", class_="bio-content biotab_0"
        )
        if info and (info_ := info.find("p") or info.find("span")):
            return_data["info"] = info_.text.strip()
        if link and not return_data.get("info"):
            movie_id: str = link.split("-")[-1].removesuffix(".html")
            res = self.client.post(
                url="https://www.mafab.hu/includes/jquery/movies_ajax.php",
                data={
                    "request": "official_bio",
                    "movie_id": movie_id,
                },
                headers={
                    "x-requested-with": "XMLHttpRequest",
                },
            )
            soup2 = load_html(res.text or "")
            if soup2 and (info_ := soup2.find("p")):
                return_data["info"] = info_.text.strip()
        genre = soup.find("meta", itemprop="description")
        if genre and (
            genre_ := find(r'<meta content="(.*)" itemprop="description"/>', str(genre))
        ):
            return_data["genre"] = [
                x.strip() for x in first(genre_.split(",")).split("|") or [""]
            ]
        year = soup.find("meta", itemprop="datePublished")
        if year and (
            year_ := find(r'<meta content="(.*)" itemprop="datePublished"/>', str(year))
        ):
            return_data["year"] = year_[0:4]

        return return_data

    def _port_data_scraper(self, site: str) -> dict[str, str]:
        """
        Extracts the description of a movie from Port.hu.
        """
        return_data = {}
        soup = load_html(site)
        script = soup.find("script", type="application/ld+json")
        if script and (info_ := orjson.loads(script.string)):
            return_data["name"] = info_.get("name", "")
            return_data["info"] = (
                info_.get("description", "").replace("\r\n", " ").strip()
            )
            return_data["genre"] = info_.get("genre", "").split()
        category = soup.find("div", class_="summary")
        if category and (category_ := category.find("span")):
            temp = category_.text.split(",")
            return_data["year"] = temp[-1].strip()
            return_data["genre"] = (temp[0] or "").split(" ")

        return return_data
