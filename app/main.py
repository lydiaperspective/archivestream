from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import secrets
import time
from pathlib import Path
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlparse

from cryptography.fernet import Fernet, InvalidToken

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

APP_USERNAME = os.getenv("APP_USERNAME", "archive")
APP_PASSWORD = os.environ["APP_PASSWORD"]
ARIA2_SECRET = os.environ["ARIA2_RPC_SECRET"]
CONFIG_DIR = Path(os.getenv("CONFIG_DIR", "/config"))
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "/downloads"))
MEDIA_ROOT = Path(os.getenv("MEDIA_ROOT", "/media"))
DB_PATH = CONFIG_DIR / "archivestream.sqlite3"
STATIC_DIR = Path(__file__).parent / "static"
IA_SEARCH = "https://archive.org/advancedsearch.php"
IA_METADATA = "https://archive.org/metadata/"
ARIA2_RPC = "http://127.0.0.1:6800/jsonrpc"

VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mkv", ".webm", ".avi", ".mov", ".mpeg", ".mpg", ".ogv", ".wmv", ".3gp", ".ts", ".m2ts", ".mts", ".vob", ".flv"}
AUDIOBOOK_EXTENSIONS = {".mp3", ".m4a", ".m4b", ".ogg", ".opus", ".flac", ".wav", ".aac", ".wma", ".aiff", ".alac", ".ape"}
DOCUMENT_EXTENSIONS = {".pdf", ".epub", ".mobi", ".azw", ".azw3", ".djvu", ".txt", ".rtf", ".doc", ".docx", ".odt", ".xls", ".xlsx", ".ppt", ".pptx", ".ods", ".odp", ".csv", ".srt", ".vtt", ".ass", ".ssa", ".sub", ".idx", ".cbz", ".cbr"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff", ".bmp"}
ARCHIVE_EXTENSIONS = {".zip", ".7z", ".tar", ".gz", ".bz2", ".xz"}
DISK_IMAGE_EXTENSIONS = {".iso", ".img", ".bin", ".cue"}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIOBOOK_EXTENSIONS | IMAGE_EXTENSIONS
NON_MEDIA_EXTENSIONS = DOCUMENT_EXTENSIONS | ARCHIVE_EXTENSIONS | DISK_IMAGE_EXTENSIONS
SUPPORTED_EXTENSIONS = MEDIA_EXTENSIONS | NON_MEDIA_EXTENSIONS
MANAGED_TASKS: dict[str, asyncio.Task] = {}

# Video extensions that ArchiveStream will offer when Internet Archive lists
# the file as public and downloadable. Rights metadata is displayed separately
# and does not control technical file availability.
CC_LICENSE_RE = re.compile(
    r"creativecommons\.org/(licenses/(by|by-sa|by-nc|by-nc-sa|by-nd|by-nc-nd)/"
    r"(1\.0|2\.0|2\.5|3\.0|4\.0)|publicdomain/zero/1\.0)",
    re.I,
)
RIGHTS_TEXT_RE = re.compile(
    r"\b(public domain|creative commons (attribution|zero)|cc0\b|"
    r"cc by(?:-sa|-nc|-nd|-nc-sa|-nc-nd)?\b)\b",
    re.I,
)


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    (MEDIA_ROOT / "Shows").mkdir(parents=True, exist_ok=True)
    (MEDIA_ROOT / "Movies").mkdir(parents=True, exist_ok=True)
    (MEDIA_ROOT / "Audiobooks").mkdir(parents=True, exist_ok=True)
    (MEDIA_ROOT / "Files").mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS downloads (
                gid TEXT PRIMARY KEY,
                identifier TEXT NOT NULL,
                title TEXT NOT NULL,
                filename TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        con.execute("""CREATE TABLE IF NOT EXISTS ia_session (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            encrypted_cookies BLOB NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS managed_downloads (
            gid TEXT PRIMARY KEY, identifier TEXT NOT NULL, title TEXT NOT NULL,
            filename TEXT NOT NULL, target_path TEXT NOT NULL, status TEXT NOT NULL,
            total INTEGER NOT NULL DEFAULT 0, completed INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        interrupted = con.execute("SELECT target_path FROM managed_downloads WHERE status IN ('queued','downloading')").fetchall()
        for row in interrupted:
            try:
                Path(row["target_path"]).unlink(missing_ok=True)
            except OSError:
                pass
        con.execute("UPDATE managed_downloads SET status='interrupted', error='The app restarted during this transfer' WHERE status IN ('queued','downloading')")


def cookie_cipher() -> Fernet:
    key_path = CONFIG_DIR / "ia-cookie.key"
    if not key_path.exists():
        key_path.write_bytes(Fernet.generate_key())
        try:
            key_path.chmod(0o600)
        except OSError:
            pass
    try:
        return Fernet(key_path.read_bytes())
    except (ValueError, OSError):
        raise HTTPException(500, "Internet Archive session encryption key is unavailable")


def get_ia_cookies() -> dict[str, str]:
    with db() as con:
        row = con.execute("SELECT encrypted_cookies FROM ia_session WHERE id=1").fetchone()
    if not row:
        return {}
    try:
        values = json.loads(cookie_cipher().decrypt(row["encrypted_cookies"]).decode("utf-8"))
        return {key: values[key] for key in ("logged-in-user", "logged-in-sig")}
    except (InvalidToken, ValueError, KeyError, TypeError):
        raise HTTPException(500, "Stored Internet Archive session could not be decrypted")


def parse_netscape_cookies(contents: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for raw in contents.splitlines():
        line = raw.strip()
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        parts = line.split("\t")
        if len(parts) != 7:
            continue
        domain, _subdomains, path, secure, expiry, name, value = parts
        if domain.lstrip(".").lower() != "archive.org" or path != "/" or secure.upper() != "TRUE":
            continue
        if name not in {"logged-in-user", "logged-in-sig"} or not value:
            continue
        try:
            expires = int(expiry)
        except ValueError:
            continue
        if expires and expires <= int(time.time()):
            continue
        found[name] = value
    if set(found) != {"logged-in-user", "logged-in-sig"}:
        raise HTTPException(400, "Cookie file must contain unexpired secure logged-in-user and logged-in-sig cookies for archive.org")
    return found


async def authenticated_archive_download(gid: str, url: str, target: Path, cookies: dict[str, str]) -> None:
    cookie_header = "; ".join(f"{k}={v}" for k, v in cookies.items())
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=30, read=None, write=30, pool=30), follow_redirects=False) as client:
            current = url
            response = None
            for _ in range(10):
                parsed = urlparse(current)
                if parsed.scheme != "https" or not parsed.hostname:
                    raise RuntimeError("Internet Archive redirected to an unsafe URL")
                headers = {"User-Agent": "ArchiveStream/1.0"}
                if parsed.hostname == "archive.org" or parsed.hostname.endswith(".archive.org"):
                    headers["Cookie"] = cookie_header
                response = await client.send(client.build_request("GET", current, headers=headers), stream=True)
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    await response.aclose()
                    if not location:
                        raise RuntimeError("Download redirect did not include a destination")
                    current = urljoin(current, location)
                    continue
                response.raise_for_status()
                break
            else:
                raise RuntimeError("Too many redirects while downloading")
            if "text/html" in response.headers.get("content-type", "").lower():
                await response.aclose()
                raise RuntimeError("Internet Archive returned a login or access page; the session may have expired or the item may be restricted")
            total = int(response.headers.get("content-length") or 0)
            with db() as con:
                con.execute("UPDATE managed_downloads SET total=?, status='downloading' WHERE gid=?", (total, gid))
            completed = 0
            with target.open("wb") as output:
                async for chunk in response.aiter_bytes(1024 * 1024):
                    if chunk:
                        output.write(chunk)
                        completed += len(chunk)
                        with db() as con:
                            con.execute("UPDATE managed_downloads SET completed=? WHERE gid=?", (completed, gid))
            await response.aclose()
        with db() as con:
            con.execute("UPDATE managed_downloads SET status='complete', total=?, completed=?, error='' WHERE gid=?", (completed, completed, gid))
    except asyncio.CancelledError:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        with db() as con:
            con.execute("UPDATE managed_downloads SET status='error', error=? WHERE gid=?", (str(exc)[:500], gid))
    finally:
        MANAGED_TASKS.pop(gid, None)



class ArchiveDirectoryParser(HTMLParser):
    """Extract direct file links from an Internet Archive /download/ directory index."""
    def __init__(self) -> None:
        super().__init__()
        self.names: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href") or ""
        parsed = urlparse(href)
        path = parsed.path.rstrip("/")
        if not path:
            return
        name = unquote(path.rsplit("/", 1)[-1])
        if name in {".", ".."} or name.startswith("?"):
            return
        self.names.add(name)


async def archive_item_files(identifier: str, metadata_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Merge metadata API files with direct files visible in the item's download directory."""
    entries: dict[str, dict[str, Any]] = {}
    for entry in metadata_data.get("files", []):
        name = str(entry.get("name") or "")
        if name:
            entries[name] = dict(entry)
    # The public directory index can expose files that are absent from a partial
    # metadata response. It is supplemental; metadata remains the source of
    # format, size, privacy, and source fields when available.
    try:
        async with httpx.AsyncClient(
            headers={"User-Agent": "ArchiveStream/1.0 (self-hosted media catalog)"},
            timeout=25,
            follow_redirects=True,
        ) as directory_client:
            response = await directory_client.get(
                f"https://archive.org/download/{quote(identifier, safe='')}"
            )
            response.raise_for_status()
            if "text/html" in response.headers.get("content-type", "").lower():
                parser = ArchiveDirectoryParser()
                parser.feed(response.text)
                for name in parser.names:
                    entries.setdefault(name, {"name": name, "format": Path(name).suffix.upper().lstrip(".")})
    except (httpx.HTTPError, ValueError):
        # Metadata API results remain usable if the directory index is unavailable.
        pass
    return list(entries.values())


def item_download_dir(identifier: str, title: str, media_type: str) -> Path:
    """Return the source-record folder under the selected media category."""
    category = {"tv": "Shows", "audiobook": "Audiobooks", "files": "Files"}.get(media_type, "Movies")
    folder_name = f"{clean_title(title, identifier)[:140]} [{identifier[:100]}]"
    return MEDIA_ROOT / category / folder_name


def downloaded_file(identifier: str, filename: str, title: str) -> bool:
    """Check both category folders and the legacy downloads location."""
    output_name = clean_title(Path(filename).name, identifier)
    candidates = (
        item_download_dir(identifier, title, "tv") / output_name,
        MEDIA_ROOT / "TV" / f"{clean_title(title, identifier)[:140]} [{identifier[:100]}]" / output_name,
        item_download_dir(identifier, title, "movie") / output_name,
        item_download_dir(identifier, title, "audiobook") / output_name,
        item_download_dir(identifier, title, "files") / output_name,
        DOWNLOAD_DIR / output_name,
        DOWNLOAD_DIR / f"{clean_title(title, identifier)} [{identifier[:100]}]" / output_name,
    )
    try:
        return any(path.is_file() and path.stat().st_size > 0 for path in candidates)
    except OSError:
        return False


def rights_allowed(metadata: dict[str, Any]) -> tuple[bool, str]:
    rights = str(metadata.get("rights") or "").strip()
    license_url = str(metadata.get("licenseurl") or metadata.get("license_url") or "").strip()
    if CC_LICENSE_RE.search(license_url):
        return True, license_url
    if RIGHTS_TEXT_RE.search(rights):
        return True, rights
    return False, rights or license_url or "No clear public-domain or Creative Commons statement"


def clean_title(value: str, fallback: str = "archive-video") -> str:
    value = re.sub(r"[^\w .()-]+", "_", value, flags=re.UNICODE).strip(" ._")
    value = re.sub(r"\s+", " ", value)
    return (value[:140] or fallback)


def aria2(method: str, params: list[Any] | None = None) -> Any:
    payload = {
        "jsonrpc": "2.0",
        "id": "archivestream",
        "method": f"aria2.{method}",
        "params": [f"token:{ARIA2_SECRET}", *(params or [])],
    }
    try:
        response = httpx.post(ARIA2_RPC, json=payload, timeout=8)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Download engine unavailable: {exc}")
    if "error" in data:
        raise HTTPException(status_code=400, detail=data["error"].get("message", "aria2 error"))
    return data.get("result")


def basic_auth_middleware(app):
    class BasicAuthMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            auth = request.headers.get("authorization", "")
            try:
                scheme, encoded = auth.split(" ", 1)
                import base64
                username, password = base64.b64decode(encoded).decode().split(":", 1)
                valid = (
                    scheme.lower() == "basic"
                    and secrets.compare_digest(username, APP_USERNAME)
                    and secrets.compare_digest(password, APP_PASSWORD)
                )
            except Exception:
                valid = False
            if not valid:
                return JSONResponse(
                    {"detail": "Authentication required"},
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="ArchiveStream"'},
                )
            return await call_next(request)
    app.add_middleware(BasicAuthMiddleware)


app = FastAPI(title="ArchiveStream", version="1.0.0")
basic_auth_middleware(app)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.on_event("startup")
def startup() -> None:
    init_db()


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


def ia_client(authenticated: bool = False) -> httpx.AsyncClient:
    headers = {"User-Agent": "ArchiveStream/1.0 (self-hosted media catalog)"}
    if authenticated:
        headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in get_ia_cookies().items())
    return httpx.AsyncClient(
        headers=headers,
        timeout=25,
        follow_redirects=not authenticated,
    )


@app.get("/api/search")
async def search(
    q: str = "",
    kind: str = "all",
    page: int = 1,
    language: str = "eng",
    tag: str = "",
    exclude_games: bool = True,
    non_media_only: bool = False,
    exclude_media_files: bool = False,
):
    q = q.strip()[:160]
    tag = tag.strip()[:100]
    if page < 1 or page > 1000:
        raise HTTPException(400, "Invalid page")

    # Internet Archive language metadata commonly uses ISO-639-2 codes.
    allowed_languages = {"any", "eng", "fre", "spa", "ger", "ita", "jpn", "por", "rus", "zho", "ara", "hin", "kor"}
    language = language.lower()
    if language not in allowed_languages:
        raise HTTPException(400, "Unsupported language filter")

    query = "mediatype:software" if non_media_only else ("mediatype:audio" if kind == "audiobooks" else "mediatype:movies")
    if non_media_only:
        # Software records commonly contain disk images, installers, and other non-media files.
        pass
    elif kind == "audiobooks":
        query += ' AND (collection:audio_bookspoetry OR collection:librivoxaudio OR subject:audiobook)'
    elif kind == "tv":
        query += ' AND (subject:"Television" OR subject:"TV" OR title:series)'
    elif kind == "movies":
        query += ' AND NOT (subject:"Television" OR subject:"TV")'
    elif kind not in {"all", "audiobooks"}:
        raise HTTPException(400, "Invalid media category")

    if language != "any":
        query += f" AND language:{language}"
    if exclude_games:
        query += ' AND NOT (subject:"video games" OR subject:"computer games" OR subject:"games")'
    if exclude_media_files:
        # Internet Archive indexes file/media types in the format field. Exclude
        # common audio, video, and image formats from the item search results.
        media_formats = (
            "MPEG4", "Matroska", "MPEG2", "MPEG1", "QuickTime", "Windows Media",
            "Flash Video", "AVI", "WebM", "Ogg Video", "3GP", "MPEG Audio",
            "MP3", "MP2", "AAC", "M4A", "FLAC", "WAVE", "WAV", "Ogg Vorbis",
            "Opus", "Apple Lossless", "WMA", "AIFF", "JPEG", "JPG", "PNG",
            "GIF", "TIFF", "BMP", "WebP", "JP2", "JPEG 2000",
            "Portable Network Graphics", "PNG image", "JPEG image",
            "Joint Photographic Experts Group"
        )
        for media_format in media_formats:
            query += f' AND NOT format:"{media_format}"'
    if tag:
        # Treat tags as literal subject phrases, not arbitrary query syntax.
        safe_tag = re.sub(r'[\\"*?{}\[\]^~]', " ", tag)
        safe_tag = re.sub(r"\s+", " ", safe_tag).strip()
        if safe_tag:
            query += f' AND subject:"{safe_tag}"'
    if q:
        # Quote and escape user text before placing it in the IA query language.
        term = q.replace("\\", " ").replace('"', " ")
        query += f' AND (title:"{term}" OR description:"{term}" OR creator:"{term}")'

    fields = [
        "identifier", "title", "description", "year", "date", "creator",
        "subject", "collection", "downloads", "rights", "licenseurl", "language"
    ]
    params = {
        "q": query,
        "fl[]": fields,
        "rows": 36,
        "page": page,
        "output": "json",
        "sort[]": "downloads desc",
    }
    async with ia_client() as client:
        try:
            response = await client.get(IA_SEARCH, params=params)
            response.raise_for_status()
            data = response.json()
        except Exception as exc:
            raise HTTPException(502, f"Internet Archive search failed: {exc}")
    docs = data.get("response", {}).get("docs", [])
    results = []
    for doc in docs:
        identifier = str(doc.get("identifier", ""))
        if not identifier:
            continue
        results.append({
            "identifier": identifier,
            "title": doc.get("title") or identifier,
            "description": doc.get("description") or "",
            "year": doc.get("year") or doc.get("date") or "",
            "creator": doc.get("creator") or "",
            "downloads": doc.get("downloads"),
            "language": doc.get("language") or "",
            "subject": doc.get("subject") or [],
            "image": f"https://archive.org/services/img/{quote(identifier, safe='')}",
            "details": f"https://archive.org/details/{quote(identifier, safe='')}",
            "download_allowed": True,
            "rights_summary": "File availability is checked when you open the item",
        })
    return {
        "page": page,
        "total": data.get("response", {}).get("numFound", 0),
        "results": results,
    }


@app.get("/api/item/{identifier}")
async def item_details(identifier: str, kind: str = "all", non_media_only: bool = False):
    if kind not in {"all", "movies", "tv", "audiobooks"}:
        raise HTTPException(400, "Invalid media category")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", identifier):
        raise HTTPException(400, "Invalid Internet Archive identifier")
    async with ia_client(authenticated=True) as client:
        try:
            response = await client.get(IA_METADATA + quote(identifier, safe=""))
            response.raise_for_status()
            data = response.json()
            archive_files = await archive_item_files(identifier, data)
        except Exception as exc:
            raise HTTPException(502, f"Could not retrieve item metadata: {exc}")
    metadata = data.get("metadata") or {}
    rights_reason = str(metadata.get("rights") or metadata.get("licenseurl") or metadata.get("license_url") or "No rights statement supplied")
    item_title = str(metadata.get("title") or identifier)
    extensions = NON_MEDIA_EXTENSIONS if non_media_only else SUPPORTED_EXTENSIONS
    files = []
    for f in archive_files:
        name = str(f.get("name") or "")
        if Path(name).suffix.lower() not in extensions:
            continue
        if f.get("private") in {"true", True} or f.get("source") == "metadata":
            continue
        size = f.get("size")
        try:
            size_bytes = int(size) if size else None
        except (TypeError, ValueError):
            size_bytes = None
        files.append({
            "name": name,
            "size": size_bytes,
            "format": f.get("format") or Path(name).suffix.upper().lstrip("."),
            "downloaded": downloaded_file(identifier, name, item_title),
            "download_url": f"https://archive.org/download/{quote(identifier, safe='')}/{quote(name, safe='')}",
        })
    return {
        "identifier": identifier,
        "title": item_title,
        "description": metadata.get("description") or "",
        "year": metadata.get("year") or metadata.get("date") or "",
        "creator": metadata.get("creator") or "",
        "subject": metadata.get("subject") or [],
        "image": f"https://archive.org/services/img/{quote(identifier, safe='')}",
        "details": f"https://archive.org/details/{quote(identifier, safe='')}",
        "rights": rights_reason,
        "download_allowed": bool(files),
        "files": files,
    }


@app.get("/api/library")
def get_library():
    """List files currently present in the downloads directory."""
    known = {}
    with db() as con:
        rows = con.execute(
            "SELECT identifier, title, filename FROM downloads"
        ).fetchall()
    for row in rows:
        known[row["filename"]] = {
            "identifier": row["identifier"],
            "title": row["title"],
        }

    items = []
    # New downloads are stored under /media/Shows, /media/Movies, or /media/Audiobooks. Also scan
    # the legacy /downloads mount so older downloads remain visible.
    for root, label in ((MEDIA_ROOT, ""), (DOWNLOAD_DIR, "Legacy downloads/")):
        try:
            if not root.exists():
                continue
            for path in root.rglob("*"):
                try:
                    if not path.is_file() or path.is_symlink():
                        continue
                    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                        continue
                    stat = path.stat()
                    if stat.st_size <= 0:
                        continue
                    relative = label + path.relative_to(root).as_posix()
                    match = known.get(path.name, {})
                    items.append({
                        "filename": path.name,
                        "path": relative,
                        "title": match.get("title") or path.stem,
                        "identifier": match.get("identifier") or "",
                        "size": stat.st_size,
                        "modified": int(stat.st_mtime),
                    })
                except OSError:
                    continue
        except OSError as exc:
            raise HTTPException(500, f"Could not scan media library at {root}: {exc}")
    items.sort(key=lambda item: item["modified"], reverse=True)
    return {"items": items, "total": len(items)}


@app.post("/api/queue")
async def queue_download(request: Request):
    body = await request.json()
    identifier = str(body.get("identifier", ""))
    filename = str(body.get("filename", ""))
    media_type = str(body.get("media_type", "")).lower()
    if media_type not in {"tv", "movie", "audiobook", "files"}:
        raise HTTPException(400, "Choose a destination category for this item")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", identifier):
        raise HTTPException(400, "Invalid identifier")
    if not filename or len(filename) > 500 or "/" in filename or "\\" in filename or filename in {".", ".."}:
        raise HTTPException(400, "Invalid filename")

    # Re-fetch metadata server-side and verify the requested file is still listed
    # as a supported public media file. Rights metadata is informational, not an availability gate.
    async with ia_client(authenticated=True) as client:
        try:
            response = await client.get(IA_METADATA + quote(identifier, safe=""))
            response.raise_for_status()
            data = response.json()
            archive_files = await archive_item_files(identifier, data)
        except Exception as exc:
            raise HTTPException(502, f"Could not verify archive item: {exc}")
    metadata = data.get("metadata") or {}

    allowed_extensions = SUPPORTED_EXTENSIONS
    match = next(
        (f for f in archive_files
         if f.get("name") == filename
         and Path(filename).suffix.lower() in allowed_extensions
         and f.get("private") not in {"true", True}
         and f.get("source") != "metadata"),
        None,
    )
    if not match:
        raise HTTPException(404, "That media file is not available for download")
    url = f"https://archive.org/download/{quote(identifier, safe='')}/{quote(filename, safe='')}"
    title = str(metadata.get("title") or identifier)
    out_name = clean_title(Path(filename).name, identifier)
    target_dir = item_download_dir(identifier, title, media_type)
    target_dir.mkdir(parents=True, exist_ok=True)
    session_cookies = get_ia_cookies()
    if session_cookies:
        gid = secrets.token_hex(8)
        target_path = target_dir / out_name
        if target_path.exists() and target_path.stat().st_size > 0:
            raise HTTPException(409, "This file is already present in the selected media folder")
        with db() as con:
            con.execute(
                "INSERT INTO managed_downloads(gid, identifier, title, filename, target_path, status) VALUES(?,?,?,?,?,'queued')",
                (gid, identifier, title, out_name, str(target_path)),
            )
        MANAGED_TASKS[gid] = asyncio.create_task(
            authenticated_archive_download(gid, url, target_path, session_cookies)
        )
    else:
        gid = aria2("addUri", [[url], {
            "dir": str(target_dir), "out": out_name, "continue": "true",
            "auto-file-renaming": "true", "allow-overwrite": "false",
        }])
    with db() as con:
        con.execute(
            "INSERT OR REPLACE INTO downloads(gid, identifier, title, filename) VALUES(?,?,?,?)",
            (gid, identifier, title, out_name),
        )
    return {"gid": gid, "message": "Added to download queue"}


@app.get("/api/queue")
def get_queue():
    active = aria2("tellActive", [[
        "gid", "status", "totalLength", "completedLength", "downloadSpeed",
        "errorMessage", "files"
    ]])
    waiting = aria2("tellWaiting", [0, 1000, [
        "gid", "status", "totalLength", "completedLength", "downloadSpeed",
        "errorMessage", "files"
    ]])
    stopped = aria2("tellStopped", [0, 1000, [
        "gid", "status", "totalLength", "completedLength", "downloadSpeed",
        "errorMessage", "files"
    ]])
    items = []
    for task in (active or []) + (waiting or []) + (stopped or []):
        with db() as con:
            row = con.execute("SELECT * FROM downloads WHERE gid=?", (task["gid"],)).fetchone()
        files = task.get("files") or []
        path = files[0].get("path", "") if files else ""
        total = int(task.get("totalLength") or 0)
        done = int(task.get("completedLength") or 0)
        items.append({
            "gid": task["gid"],
            "title": row["title"] if row else Path(path).name or "Archive download",
            "filename": row["filename"] if row else Path(path).name,
            "status": task.get("status"),
            "total": total,
            "completed": done,
            "progress": round(done * 100 / total, 1) if total else 0,
            "speed": int(task.get("downloadSpeed") or 0),
            "error": task.get("errorMessage") or "",
        })
    with db() as con:
        managed = con.execute("SELECT * FROM managed_downloads ORDER BY created_at DESC").fetchall()
    for task in managed:
        total = int(task["total"] or 0)
        done = int(task["completed"] or 0)
        items.append({
            "gid": task["gid"], "title": task["title"], "filename": task["filename"],
            "status": task["status"], "total": total, "completed": done,
            "progress": round(done * 100 / total, 1) if total else 0,
            "speed": 0, "error": task["error"] or "",
        })
    return {"items": items}


@app.post("/api/queue/{gid}/pause")
def pause(gid: str):
    return {"result": aria2("pause", [gid])}


@app.post("/api/queue/{gid}/resume")
def resume(gid: str):
    return {"result": aria2("unpause", [gid])}


@app.delete("/api/queue/{gid}")
def remove(gid: str):
    with db() as con:
        managed = con.execute("SELECT target_path, status FROM managed_downloads WHERE gid=?", (gid,)).fetchone()
    if managed:
        task = MANAGED_TASKS.get(gid)
        if task:
            task.cancel()
        if managed["status"] != "complete":
            try:
                Path(managed["target_path"]).unlink(missing_ok=True)
            except OSError:
                pass
        with db() as con:
            con.execute("DELETE FROM managed_downloads WHERE gid=?", (gid,))
            con.execute("DELETE FROM downloads WHERE gid=?", (gid,))
        return {"result": "removed"}
    try:
        result = aria2("remove", [gid])
    except HTTPException:
        result = aria2("removeDownloadResult", [gid])
    with db() as con:
        con.execute("DELETE FROM downloads WHERE gid=?", (gid,))
    return {"result": result}


@app.get("/api/ia-session")
def ia_session_status():
    with db() as con:
        row = con.execute("SELECT updated_at FROM ia_session WHERE id=1").fetchone()
    return {"connected": bool(row), "updated_at": row["updated_at"] if row else None}


@app.post("/api/ia-session")
async def import_ia_session(request: Request):
    raw = await request.body()
    if not raw or len(raw) > 65536:
        raise HTTPException(400, "Upload a Netscape-format cookie file smaller than 64 KB")
    try:
        contents = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "Cookie file must be UTF-8 text")
    cookies = parse_netscape_cookies(contents)
    encrypted = cookie_cipher().encrypt(json.dumps(cookies).encode("utf-8"))
    with db() as con:
        con.execute(
            "INSERT INTO ia_session(id, encrypted_cookies, updated_at) VALUES(1,?,CURRENT_TIMESTAMP) "
            "ON CONFLICT(id) DO UPDATE SET encrypted_cookies=excluded.encrypted_cookies, updated_at=CURRENT_TIMESTAMP",
            (encrypted,),
        )
    return {"connected": True, "message": "Internet Archive session imported"}


@app.delete("/api/ia-session")
def remove_ia_session():
    with db() as con:
        con.execute("DELETE FROM ia_session WHERE id=1")
    return {"connected": False, "message": "Internet Archive session removed"}


@app.get("/api/health")
def health():
    return {"ok": True, "service": "ArchiveStream"}
