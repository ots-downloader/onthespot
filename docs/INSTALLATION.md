# Installation

OnTheSpot's production web build is a single application: one FastAPI process
serves the API and the compiled React UI on port `6767`.

## Docker Compose (recommended)

Requirements:

- Docker Engine or Docker Desktop with Docker Compose v2
- Enough free space for the selected media and config folders

Make a folder, download `compose.yml` into it, and start:

```bash
mkdir onthespot
cd onthespot
curl -LO https://raw.githubusercontent.com/ots-downloader/onthespot/fastapi-dev/compose.yml
docker compose up -d
docker compose ps
```

In Windows PowerShell, type `curl.exe` instead of `curl`.

Compose pulls the published image. On first start the container makes the
`otsdata` folders next to `compose.yml` and makes sure user and group `1000`
can write to them. A `.env` file is optional; every setting has a default.

Open `http://127.0.0.1:6767` on the Docker host, or
`http://SERVER-IP:6767` from another device on the same private network. API
documentation is available at `/docs` on the same address.

Follow startup logs with:

```bash
docker compose logs -f onthespot
```

Stop the container without deleting persisted data:

```bash
docker compose down
```

### Persistent folders

By default, data is stored under `./otsdata`. To use other folders, create a
`.env` file next to `compose.yml` and set the paths there.
[`.env.example`](../.env.example) lists every value. To start from it, download
it as `.env`:

```bash
curl -L -o .env https://raw.githubusercontent.com/ots-downloader/onthespot/fastapi-dev/.env.example
```

The folder variables are:

| Variable | Container destination | Contents |
| --- | --- | --- |
| `ONTHESPOT_MUSIC_DIR` | `/root/Music/OnTheSpot` | downloaded audio |
| `ONTHESPOT_VIDEO_DIR` | `/root/Videos/OnTheSpot` | downloaded video |
| `ONTHESPOT_CONFIG_DIR` | `/root/.config/onthespot` | settings, accounts, cached sessions, playlist automation, statistics, and uploaded YouTube cookies |
| `ONTHESPOT_WEB_PORT` | container port `6767` | host port used to open the application |

Back up the configured host folders, especially `ONTHESPOT_CONFIG_DIR`. API
credentials and account sessions are stored in that private folder, not in the
Git repository or Docker image.

### Other settings

Set these in `.env` as well:

| Variable | Default | Use |
| --- | --- | --- |
| `PUID` | `1000` | user ID the app runs as; it must be able to write to the data folders |
| `PGID` | `1000` | group ID the app runs as |
| `ONTHESPOT_IMAGE` | `moddroid94/ots-dl:latest` | image to run |
| `ONTHESPOT_BGUTIL_URL` | blank | URL of the bgutil PO token server for YouTube Music; blank means the `bgutil-provider` container that `compose.yml` starts |

On each start the container checks that the app user (`PUID:PGID`) can write
to each data folder. A folder it can already write to is left alone. If it
cannot, the container changes the owner of the config folder, with its
contents, and of the top music and video folders only, never the files inside
your library. If that fails, for example on some network shares, the container
logs a warning and starts anyway. A container started with `user:` in your own
compose file, or with `docker run --user`, skips this step.

With rootless Docker or Podman, set `PUID=0` and `PGID=0`, because root in the
container is already your own user.

`docker compose exec onthespot <command>` runs as root. If the command writes
to the data folders, add `--user 1000:1000` (or your `PUID:PGID`) after `exec`,
so the app can still change the files it makes.

### Security settings

The app checks each request before it answers. These checks are on by default,
and most home installs need no setup. You can open the app by:

- an IP address, such as `192.168.1.50`
- `localhost`
- a name with no dot, such as `nas`
- a name that ends in `.local`, `.localhost`, `.localdomain`, `.home`,
  `.home.arpa`, `.internal` or `.lan`

The app refuses any other address, and it refuses changes that other websites
try to make. A normal link to the app still works. It also stops other websites
from showing the app inside their own page (see **Dashboards** below).

These checks stop other websites from using the app through your browser.
They do not stop a person or a device on your network: anyone who can open the
app has full control of it, unless you set `ONTHESPOT_API_TOKEN`. So do not
open the app's port to the internet.

| Variable | Default | Use |
| --- | --- | --- |
| `ONTHESPOT_ALLOWED_HOSTS` | not set | more names you use to open the app, separated by commas or spaces; `*.example.com` allows every name that ends in `.example.com`; the app ignores `https://` and a port |
| `ONTHESPOT_CORS_ORIGINS` | not set | full web addresses that may send requests to the app, separated by commas or spaces, such as `https://music.example.com`; only `http://` and `https://` addresses work, and `*` does not |
| `ONTHESPOT_FRAME_ANCESTORS` | not set | full web addresses of dashboards that may show the app inside their own page, separated by commas or spaces |
| `ONTHESPOT_API_TOKEN` | not set | a secret that each browser must give once before it can use the app |

Put the ones you need in the `.env` file next to `compose.yml`, for example:

```dotenv
ONTHESPOT_ALLOWED_HOSTS=music.example.com
```

Then run `docker compose up -d`. A blank value is the same as no value. If the
app cannot use an entry in the first three, it skips the entry and writes a
warning to the log.

**Domain or Tailscale name.** If you open the app by a public name, such as
`music.example.com` or `nas.your-tailnet.ts.net`, add that name to
`ONTHESPOT_ALLOWED_HOSTS`. Do the same for a router name that is not in the
list above, such as `nas.fritz.box`. Without it the page shows "OnTheSpot does
not accept the address" and the name to add.

The value `*` turns the address check off. That removes the protection against a
hostile website that points its own name at the app, so use `*` only for a short
test. The check on other websites stays on.

**Reverse proxy.** If the proxy passes on the original `Host` header with its
port, only the rule above applies. If the proxy changes the `Host` header, or
drops a port that is not 80 or 443, the page opens but its buttons fail with
the notice "Request refused". Then set `ONTHESPOT_CORS_ORIGINS` to the address
in your browser, such as `https://music.example.com`, with the port if it has
one. In nginx, `proxy_set_header Host $host;` drops the port. Write
`proxy_set_header Host $http_host;` to keep it.

**Dashboards.** By default no other website can show the app inside its own
page. If you use a dashboard that does this, set `ONTHESPOT_FRAME_ANCESTORS` to
the dashboard's address, such as `https://dash.example.com` or
`http://nas:3000`. If the dashboard uses `https`, the app must use it too. If
you also set a token, the dashboard must have the same host or domain name as
the app.

**Token.** With `ONTHESPOT_API_TOKEN` set, open
`http://SERVER-IP:6767/auth?t=YOUR-TOKEN` once in each browser. The app then
stores a cookie and opens the UI. You may need to do this again after you close
the browser. Use a long random value with only letters, digits, `-` and `_`.
When you open that link, the token appears in the container's own output
(`docker logs`), so keep those logs private.

**FFmpeg arguments.** The **Custom FFmpeg Arguments** setting (`ffmpeg_args`)
takes only the options below. You can add a stream name to an option, such as
`-b:a`.

| Kind | Options |
| --- | --- |
| Codec | `-c`, `-codec`, `-acodec`, `-profile`, `-preset`, `-tune`, `-strict`, `-application`, `-frame_duration`, `-vbr` |
| Bitrate and quality | `-b`, `-ab`, `-maxrate`, `-minrate`, `-bufsize`, `-q`, `-qscale`, `-aq`, `-crf`, `-compression_level`, `-cutoff` |
| Sound format | `-ar`, `-ac`, `-sample_fmt`, `-channel_layout`, `-ch_layout` |
| Tags and container | `-metadata`, `-map_metadata`, `-id3v2_version`, `-write_id3v1`, `-write_xing`, `-movflags` |
| Filters | `-af`, `-filter` |
| Trim | `-ss`, `-t`, `-to` |
| Other | `-threads`, `-loglevel`, `-v`, `-vn`, `-an`, `-sn`, `-dn`, `-hide_banner`, `-nostats` |

`-af` and `-filter` take only these filters: `acompressor`, `afade`, `aformat`,
`alimiter`, `apad`, `aresample`, `atempo`, `atrim`, `bass`, `dynaudnorm`,
`equalizer`, `highpass`, `loudnorm`, `lowpass`, `pan`, `silenceremove`,
`treble`, `volume`. Filter values cannot contain quotes or square brackets.

`-ss`, `-t` and `-to` take a time, such as `5`, `1:30` or `200ms`. They cut every
file the app converts, and the part they cut off is not kept. A track shorter
than the `-ss` time becomes an empty file. The `-to` time must be later than the
`-ss` time.

The app does not re-encode video, so `-crf`, `-preset` and `-tune` do not change
video files. `-preset` stops every conversion if your FFmpeg has no encoder that
takes it.

No argument can contain a slash, a backslash or a control character. If a saved
value is not allowed, the app uses the default and writes a warning to the log.

### Images

| Image | Tags |
| --- | --- |
| `moddroid94/ots-dl` (Docker Hub) | the version on each release; `latest` on each full release (not a pre-release) |
| `ghcr.io/ots-downloader/onthespot` | the version on each release; `latest` on each full release (not a pre-release); `edge` each night that `fastapi-dev` has new commits |

Both are built for `linux/amd64` and `linux/arm64`. To run the newest
unreleased build, set `ONTHESPOT_IMAGE=ghcr.io/ots-downloader/onthespot:edge`.
`:edge` is most often less than a day behind the `fastapi-dev` branch. If
GitHub skips a nightly run, it stays behind until the night after the next
push.

### Build the image from source

Clone the repository and build with `compose.build.yml`:

```bash
git clone --branch fastapi-dev --single-branch https://github.com/ots-downloader/onthespot.git
cd onthespot
docker compose -f compose.build.yml up -d --build
```

The build reads the version from the clone's git, so a bug report can point
at a commit. Edits you have not committed do not show in it. To override
it, set `ONTHESPOT_VERSION` for that one command.
Do not put it in `.env`: the value would stay the same across later builds,
and the app would then ask you to update when you already have.

If you build from a fork, fetch the upstream tags first, or set
`ONTHESPOT_VERSION`. Old tags give an old version, and the app then offers an
update you already have.

```bash
git fetch https://github.com/ots-downloader/onthespot.git --tags
```

Building needs BuildKit, the default in Docker Engine 23+ and Compose v2.

> [!WARNING]
> `compose.yml` alone has no build settings, so `docker compose up -d --build`
> runs the published image and prints no error. The
> `-f compose.yml -f compose.build.yml` command from the last release is
> replaced by the one above.

## Unraid

Put `compose.yml` in its own folder as above, and use absolute Unraid paths in
a `.env` file next to it, for example:

```dotenv
PUID=99
PGID=100
ONTHESPOT_WEB_PORT=6769
ONTHESPOT_MUSIC_DIR=/mnt/user/Music/OnTheSpot
ONTHESPOT_VIDEO_DIR=/mnt/user/Videos/OnTheSpot
ONTHESPOT_CONFIG_DIR=/mnt/user/appdata/onthespot
```

`PUID=99` and `PGID=100` are Unraid's usual `nobody:users`.

Then run `docker compose up -d` and open
`http://UNRAID-IP:6769`. The default Compose deployment uses bridge networking
and exposes only the web port.

To add a Spotify account, open **Accounts → Add account → Spotify** and choose
**Sign in with Spotify**. OnTheSpot shows a short code and a link. On any
device, open https://spotify.com/pair, enter the code, and approve the
sign-in. OnTheSpot then stores the account. This works in Docker, on Unraid, and
over Tailscale or any remote setup. It needs no open port and no helper script.
The account must be Spotify Premium. To replace saved credentials that no
longer work, sign in again with the same account.

The older "Remote access" companion option is gone. v2.0.4 removed it from the
Accounts page and removed its `/companion` helper folder from this branch. A
container on v2.0.3 or older still shows the companion steps, but they fail
because the helper is no longer here. Update the container and use **Sign in
with Spotify**.

Playlist sorting uses Spotify OAuth, which is separate from the download
worker login. Local installations can use the displayed `127.0.0.1` callback.
A remotely opened installation needs a private HTTPS address or HTTPS reverse
proxy; enter the exact callback shown by OnTheSpot in the Spotify Developer
Dashboard. Do not make the whole application public merely to complete OAuth.

## Run the production build from source

Requirements:

- Python 3.12
- [uv](https://docs.astral.sh/uv/)
- Node.js 22 with npm
- FFmpeg available on `PATH`

Build the UI and start the same single-process server used by Docker:

```bash
cd ui
npm ci
npm run build
cd ..
uv run --project api uvicorn onthespot.main:app --app-dir api/src --host 127.0.0.1 --port 6767
```

Open `http://127.0.0.1:6767`.

On Windows, settings are stored under `%APPDATA%\onthespot` and media defaults
to the current user's Music and Videos folders. On Linux, settings default to
`~/.config/onthespot`.

## Frontend development

The app refuses requests from other web addresses, and Vite serves the UI on its
own port. So set `ONTHESPOT_CORS_ORIGINS` to Vite's address in the terminal
where you run the backend command above:

```bash
export ONTHESPOT_CORS_ORIGINS=http://localhost:3000
```

In PowerShell, use `$env:ONTHESPOT_CORS_ORIGINS = "http://localhost:3000"`.

Tell the UI where the API is, in a file named `ui/.env.local`:

```dotenv
VITE_API_URL=http://localhost:6767
```

Then start Vite in a second terminal:

```bash
cd ui
npm ci
npm run dev
```

Open `http://localhost:3000`. If you use another address, such as
`http://127.0.0.1:3000`, put that one in `ONTHESPOT_CORS_ORIGINS`.
The **Download File** button in the queue does not work in this setup, because
the UI and the API have different addresses.
The production Docker image does not run Vite and does not require a separate
frontend port.

## Updating

Keep the configured data folders, pull the new image, and restart:

```bash
docker compose pull
docker compose up -d
```

If you build from source, pull the branch instead:

```bash
git pull --ff-only
```

Then run the build command from
[Build the image from source](#build-the-image-from-source) again. The
`-f compose.build.yml` flag is needed. Without it the command runs the
published image and does not build your checkout.

The app reports its version in one of these ways:

- A release image: the release tag.
- An `:edge` image: the newest tag plus the commits since it, such as
  `v2.0.5-4-g14eda2c`.
- A source run: the same form, read from git. A clone with no version tags
  reports `dev-` and the commit, such as `dev-14eda2c`; a copy with no git
  reports `dev`.
- A local Docker build from a clone: the same form, read from git at build
  time. A clone with no version tag in the history it holds, such as a
  shallow clone that stops short of the last tag, reports `dev-` and the
  commit. A fork without the newest upstream tags reports an old version. A
  zip download or a git worktree reports `dev`. If `ONTHESPOT_VERSION` was set
  at build time, its value wins.

`dev` and `dev-…` builds are never offered updates; all others are offered the
next release. The version replaces any version saved in an older config volume
at startup.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Container is unhealthy | `docker compose logs onthespot`; confirm port 6767 is not already in use and the config folder is writable; if you set `ONTHESPOT_API_TOKEN`, use only letters, digits, `-` and `_` in it |
| Permission errors in the data folders | `docker compose logs onthespot` for a "not writable" warning; set `PUID` and `PGID` to the host user that owns the folders |
| UI opens but requests fail | Use the same origin that served the page; do not configure a separate API URL for production |
| Spotify worker is not visible | Use **Sign in with Spotify** in Accounts; enter the code at spotify.com/pair on any device |
| Playlist OAuth returns elsewhere | Save the exact callback currently shown in Playlist sorting and in the Spotify Developer Dashboard |
| YouTube asks for sign-in | Upload a fresh Netscape-format `cookies.txt` through the YouTube Music account setup; browser-profile import only works when the browser runs on the API host |
| Settings disappear after rebuild | Confirm `ONTHESPOT_CONFIG_DIR` is an existing persistent host path mounted at `/root/.config/onthespot` |
