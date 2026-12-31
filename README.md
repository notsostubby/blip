# blip

A live 3D radar of the aircraft around you, in the browser — with FAA airspace drawn as 3D volumes over shaded terrain, and a headset mode for Apple Vision Pro and other WebXR devices.

![blip showing live traffic, airspace and terrain within 100 miles of KRDU](docs/demo.gif)

*Thirty seconds of real traffic around Raleigh-Durham, played back in five.*

blip started as a browser version of **[squawk](https://github.com/cankatabaci/squawk)** by Cankat Abacı, a terminal ATC radar built on the OpenSky Network. Its OpenSky client, data models and distance/bearing maths are taken from that project; see [Credits](#credits).

## What it shows

- **Live aircraft** from the [OpenSky Network](https://opensky-network.org), at their real bearing, distance and altitude, moving smoothly between updates and leaving trails
- **Airspace** — Class B, C, D and E, plus restricted, prohibited, warning, MOA and alert areas — as translucent 3D volumes from floor to ceiling (US only)
- **Terrain** as shaded relief on a 100 m grid, raised in 3D
- **State lines, coastline, freeways and cities**
- A **3D view** you can rotate and zoom, a **flat 2D map**, and a **VR view** for headsets
- Jump to any US airport by typing its code

## Quick start

You need Python 3.11 or newer. With [pipx](https://pipx.pypa.io):

```bash
pipx install git+https://github.com/notsostubby/blip
blip
```

Or from a copy of the code, which is also how to work on it:

```bash
git clone https://github.com/notsostubby/blip
cd blip
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/blip
```

Then open <http://localhost:5757>. It starts at **KRDU with a 100-mile radius**; type an airport code in the **AIRPORT** box, or use **⚙ Location**, to move somewhere else.

It works without an OpenSky account. A free account raises OpenSky's daily request allowance — see [Configuration](#configuration-and-secrets).

## Options

```bash
blip --lan --port 8080
```

| Option | Meaning |
|---|---|
| `--port <n>` | Port to serve on (default 5757) |
| `--lan` | Also serve to other devices on the local network. The default is this machine only |
| `--https` | As `--lan`, plus HTTPS on the next port up (5758 by default). Needed for the headset view |
| `--lat <deg>` `--lon <deg>` | Use this location for this run |
| `--radius <miles>` | Use this radius for this run (2–300) |

With `--lan` or `--https` there is no login: anyone who can reach the port can view the page and change the saved location. Use it on networks you trust, and open the port in your firewall if you run one.

## Controls

| | |
|---|---|
| Drag | Rotate (3D) or pan (2D) |
| Scroll | Zoom |
| Double-click | Reset the view |
| Click or hover an aircraft | Flight level, speed, heading, squawk, country |
| **3D / 2D** buttons, or `V` | Switch view |
| **VR** button | Headset view, where available |
| **AIRPORT** box | Move to a US airport by FAA or ICAO code (`RDU`, `KRDU`, `5W5`, `PANC`) |
| **B C D E**, **R**, **MOA** | Show or hide each kind of airspace |
| **TERRAIN BORDERS ROADS CITIES** | Show or hide each map layer |
| **Altitude ×** slider | How much taller than true scale altitude is drawn |
| `R` | Refresh now |

Distances are in statute miles, speeds in knots, altitudes in feet.

## Headset view

![The headset scene, drawn on an ordinary screen](docs/screenshot-headset.png)

```bash
blip --https
```

In the headset's browser open `https://<this machine's address>:5758` and press **VR**. The airspace appears as a model about 90 cm across, floating in front of you.

- **Pinch and move one hand** to carry it
- **Pinch with both hands** to turn it and resize it, up to room size so you can stand inside
- **Look at an aircraft and tap** to select it; tap empty space to clear

The headset view uses the layer buttons and altitude scale as they were set on the page. It is fully immersive: Safari on visionOS does not offer passthrough to web pages.

**Trusting the page.** Browsers only allow VR on secure pages, and no public authority issues certificates for private addresses, so blip signs its own. Either accept the browser's warning, or install blip's certificate authority on the headset once: open `http://<address>:5757/ca.crt`, install the profile under Settings → General → VPN & Device Management, then switch it on under Settings → General → About → Certificate Trust Settings.

Adding `?xrtest` (or `?xrtest=top`, `low`, `inside`) to the page address draws the headset scene on an ordinary screen.

## Configuration and secrets

**Nothing secret or personal is stored in the project folder.** Everything lives in your user profile:

| File | Holds |
|---|---|
| `~/.config/blip/config.json` | Location, radius and (optionally) OpenSky credentials. Written by the app when you change location; kept readable only by you |
| `~/.local/share/blip/local-ca.pfx` | Private key of the local HTTPS authority, created the first time `--https` is used; readable only by you |
| `~/.local/share/blip/*.json`, `*.bin` | Downloaded airspace, map and terrain data |

On Windows these are under `%APPDATA%\blip` and `%LOCALAPPDATA%\blip`.

### OpenSky credentials

Create an API client in your [OpenSky account](https://opensky-network.org), then give blip the client ID and secret in one of these ways:

1. **Environment variables**

   ```bash
   export BLIP_OpenSky__ClientId="…"
   export BLIP_OpenSky__ClientSecret="…"
   ```

2. **The config file.** Copy [`config.example.json`](config.example.json) to `~/.config/blip/config.json` and fill in the `OpenSky` section. Changing location in the app keeps that section intact.

3. **An existing squawk setup.** If the terminal squawk is configured on the same machine, blip reads the credentials from `~/.config/squawk/config.json` and never writes to that file.

Environment variables win over the config file, which wins over squawk's file. The `.gitignore` also refuses `config.json`, `.env`, keys and certificates, in case a copy ever ends up in the project folder.

### OpenSky usage

OpenSky is only queried while a page is open, and at most once every 30 seconds however many people are watching. Each query costs credits according to the area covered; with a 4,000-credit daily allowance, about 155 miles is the largest radius that can run around the clock.

## Data sources

| Layer | Source | Kept for |
|---|---|---|
| Aircraft | [OpenSky Network](https://opensky-network.org) REST API | live |
| Class airspace, special-use airspace, airports | FAA open data (ArcGIS feature services) | 28 days (airport lookups are live) |
| State lines, freeways, cities | Esri Living Atlas (US Census, freeway system, major cities) | 1 year |
| Terrain | [Terrain Tiles](https://registry.opendata.aws/terrain-tiles/) on AWS (Mapzen terrarium) | 1 year |

Each is downloaded once per location and radius and reused from disk; a stored copy stays in use if a refresh fails. The first visit to a new location takes about half a minute while terrain is built, and stores roughly 20 MB.

Limits worth knowing:

- Airspace, airports, roads and cities are **US only**. Aircraft and terrain work worldwide.
- Special-use airspace is drawn whether or not it is currently active.
- Class E has no charted ceiling, so only its floor is drawn; it is off by default.
- Airspace limits given as a height above ground use the terrain height at the middle of each area.
- **This is not for navigation.**

## How it is built

```
blip/
  __main__.py       Command line: options, addresses, starts the web server
  app.py            The web application: endpoints, host filter, the page's files
  config.py         Settings: defaults, config files, environment, saving the location
  radar.py          The latest OpenSky snapshot and the state the page polls
  opensky.py        OpenSky client with OAuth2 (ported from squawk)
  geo.py            Distance, bearing, bounding box (ported from squawk)
  airspace.py       FAA class and special-use airspace
  mapdata.py        State lines, freeways, cities
  terrain.py        Elevation grid from terrain tiles
  airports.py       Airport code lookup
  arcgis.py         Feature-service queries
  store.py          Where files live, and the on-disk store for downloaded data
  certs.py          Local HTTPS authority and server certificate
  web/
    index.html      The page: 3D and 2D views, drawn on a canvas, no libraries
    xr.js           The headset view
    vendor/         three.js, used only by the headset view
```

The server is Python: [FastAPI](https://fastapi.tiangolo.com) on uvicorn, with httpx, NumPy, Pillow and cryptography. It has no database and no build step. Endpoints: `/api/state` (aircraft), `/api/airspace`, `/api/map`, `/api/terrain`, `/api/airport?code=`, and `POST /api/config` (save location).

Two address options help when something is slow: `?perf` shows where each frame's time goes, and `?dpr=1` forces a lower drawing resolution.

## Credits

- **[squawk](https://github.com/cankatabaci/squawk)** by Cankat Abacı — the original terminal radar this project grew from. `blip/opensky.py` and `blip/geo.py` are Python ports of its OpenSky client, data model and distance/bearing maths. squawk is released under the MIT licence.
- **[three.js](https://threejs.org)** — MIT licence, in `blip/web/vendor/` with its licence file.
- Flight data from **The OpenSky Network**, <https://opensky-network.org>.
- Airspace and airport data from the **FAA**; map layers from **Esri** and the **US Census Bureau**; terrain from the **Terrain Tiles** open dataset (Mapzen, with data from USGS and others).

## Licence

MIT — see [LICENSE](LICENSE).
