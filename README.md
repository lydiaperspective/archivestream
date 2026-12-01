# ArchiveStream

A self-hosted catalog for discovering Internet Archive videos and audiobooks, inspecting metadata and artwork, and queuing a broad range of supported files for download.

## File availability and rights information

- ArchiveStream combines supported files from an Internet Archive item's metadata API with direct file links visible in its `/download/<identifier>` directory listing. This can surface files shown in the directory index even when they are missing from the metadata file array. It lists direct files (not subdirectory contents), including video, audio/audiobook, ebooks and documents, images, comic-book archives, and common compressed archives.
- Audiobook search includes Internet Archive's audiobook collections and records labeled with audiobook subjects.
- The app re-fetches an item's metadata and directory listing on the server before queueing a file, verifies that the exact filename is present in one of those sources, and enforces a supported, non-executable file extension. Files marked private or as metadata in the metadata API are excluded.
- Rights metadata is displayed as information only; missing or unrecognized rights metadata does not disable a listed file.
- Supported formats include common video (MP4, MKV, WebM, AVI, MOV), audio (MP3, M4A, M4B, FLAC, WAV, OGG), documents and ebooks (PDF, EPUB, MOBI, DOCX, XLSX, PPTX, TXT), images, subtitles, comic archives (CBZ/CBR), and compressed archives (ZIP, 7Z, TAR, GZ), and disk images (ISO, IMG). Executables and installer packages are not offered.
- A file may still fail at the download host if Internet Archive restricts access or the item changes after it is listed. Check the original item record and applicable rights before downloading or reusing content.

## Requirements

- Rootless Podman
- `podman-compose` or `podman compose`
- Host directory `/data/Media` with `Shows`, `Movies`, `Audiobooks`, and `Files` subdirectories
- Legacy host directory `/data/downloads` remains mounted for existing downloads
- TCP port 8090 available (configurable)

## Install

From the directory where you keep your Podman projects:

```bash
mkdir -p ~/pods/archivestream
cd ~/pods/archivestream
```

Extract the project archive here, then prepare configuration:

```bash
cp .env.example .env
mkdir -p config /data/downloads /data/Media/Shows /data/Media/Movies /data/Media/Audiobooks /data/Media/Files
chmod 700 config
```

Generate two different secrets:

```bash
openssl rand -hex 32
```

Put one generated value in `APP_PASSWORD` and another in `ARIA2_RPC_SECRET` in `.env`. Do not reuse passwords or publish the `.env` file.

Ensure the rootless container user can write to both bind mounts. This application runs as UID/GID 1000:1000:

```bash
sudo chown -R 1000:1000 config
sudo chown -R 1000:1000 /data/downloads /data/Media
```

**Important:** the last command changes ownership of the entire shared downloads directory. If that directory already contains files with ownership you need to preserve, do not run it blindly. Instead, grant UID 1000 write access using an appropriate group or ACL, for example:

```bash
sudo setfacl -Rm u:1000:rwx /data/downloads /data/Media
sudo setfacl -Rdm u:1000:rwx /data/downloads /data/Media
```

Build and start:

```bash
podman compose up -d --build
```

If you use the external `podman-compose` provider:

```bash
podman-compose up -d --build
```

Open:

```text
http://SERVER-IP:8090
```

The browser will request HTTP Basic Authentication. Use the username and password from `.env`.

## Directory layout

```text
archivestream/
├── app/
│   ├── main.py
│   └── static/
│       ├── index.html
│       ├── style.css
│       └── app.js
├── config/                 # SQLite DB, aria2 session, encrypted IA session key
├── compose.yaml
├── Dockerfile
├── entrypoint.sh
├── requirements.txt
└── .env
```

### Internet Archive account session

Open **Settings** and import a browser-exported Netscape-format cookie file for your own Internet Archive account. ArchiveStream extracts only the secure `logged-in-user` and `logged-in-sig` cookies for `archive.org`; the values are encrypted before storage in the app database. The encryption key is stored in the protected `/config` directory. The session status never exposes cookie values. You can replace or remove the imported session at any time. If it expires, import a fresh export.

Use HTTPS when accessing ArchiveStream over a network. Protect the `/config` bind mount and backups: the cookie-encryption key and encrypted session are both stored there, so this protects against casual disclosure of the database but not compromise of the host or config volume. Authenticated downloads use a streaming downloader that sends the session cookies only to HTTPS `archive.org` hosts; cookies are not forwarded to external download/CDN redirect hosts. An HTML login/access page is treated as a failed download rather than saved as media. This feature uses your own account permissions and does not bypass lending, borrowing limits, or other access restrictions.

The Discover search also includes filters: language (English by default, or choose any language / a specific language), a subject/tag phrase, an **Exclude video games** toggle enabled by default, an **Exclude common media files** toggle, and **Non-media files only**. The media exclusion filter excludes common audio, video, and image formats using Internet Archive format metadata. The non-media filter searches Internet Archive software records and lists supported disk images (including ISO), archives, documents, and ebooks while excluding video, audio, and image files from each item. Turn it off to return to the normal video/audiobook search. These filters are applied together with the text search. The tag filter searches Internet Archive subject metadata; it is not a general full-text tag index. Use **Clear filters** to restore English plus the default video-game exclusion.

When you open an item, choose **Movie → Movies** or **TV show → Shows** before adding its files to the queue. All files from the same Internet Archive source record are grouped into one source folder under the selected category, for example `/data/Media/Shows/Show Name [archive-id]/` or `/data/Media/Movies/Movie Title [archive-id]/`. The selection applies to every file queued from that item while its details are open. The **Library** tab scans both `/data/Media` and the legacy `/data/downloads` directory, so older files remain visible.

## Useful commands

```bash
podman compose logs -f archivestream
podman compose ps
podman compose restart archivestream
podman compose down
podman compose up -d --build
```

The aria2 JSON-RPC listener is bound to loopback inside the application container and is not published to the host.

## Network and security

- Port 8090 is the only published port.
- The app has HTTP Basic Authentication. Use a strong password.
- Do not expose port 8090 directly to the public internet. Prefer a trusted LAN or private Tailscale access; if reverse-proxying it, use HTTPS.
- The application does not need privileged mode or a Podman socket.
- Internet Archive artwork and metadata are loaded from archive.org.
- The app makes read-only Internet Archive API requests and downloads selected files from `archive.org`.

## Troubleshooting

### Container cannot write to the media folders

The container runs as UID/GID 1000:1000 and needs write access to `/data/Media/Shows`, `/data/Media/Movies`, `/data/Media/Audiobooks`, `/data/Media/Files`, and the legacy `/data/downloads` mount. Check permissions:

```bash
stat -c '%u:%g %A %n' /data/Media /data/Media/Shows /data/Media/Movies /data/downloads config
```

### Container cannot write to /downloads

Check the host permissions:

```bash
stat -c '%u:%g %A %n' /data/downloads config
```

The process runs as `1000:1000`. Adjust ownership or ACLs without disrupting other services sharing the directory.

### A listed file cannot be downloaded

ArchiveStream checks the item's current metadata and only queues listed files with supported extensions. If a file disappears, is marked private, or is restricted by Internet Archive, the queue request or transfer may fail. For items that require your own account, import a current Internet Archive cookie export in Settings. An expired session or an item your account cannot access will not be bypassed. Rights metadata is informational and does not disable listed files.

### aria2 RPC is unavailable

Check logs:

```bash
podman logs archivestream
```

The app starts aria2 internally. Restart the container if its RPC process has stopped.

### SELinux bind mount labeling

The compose file uses `:Z` for private relabeling. If `/data/downloads` or `/data/Media` is already shared with other containers, use `:z` instead of `:Z` on the corresponding mount so multiple containers can share the SELinux label. Keep permissions and labels consistent with your other media services.
