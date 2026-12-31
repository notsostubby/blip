"""Command line: `blip`, or `python -m blip`."""

import argparse
import asyncio
import socket

import uvicorn

from . import __version__, certs, config
from .app import create_app


def lan_addresses() -> list[str]:
    """This machine's IPv4 addresses on the local network."""
    found = []
    try:
        # No packet is sent: connecting a UDP socket just asks the system which address it would use.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            found.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    return [a for a in dict.fromkeys(found) if not a.startswith("127.") and a != "0.0.0.0"]


def main() -> None:
    parser = argparse.ArgumentParser(prog="blip", description="A live 3D radar of the aircraft around you, in the browser.")
    parser.add_argument("--port", type=int, help="port to serve on (default 5757)")
    parser.add_argument("--lan", action="store_true", help="also serve to other devices on the local network")
    parser.add_argument("--https", action="store_true",
                        help="as --lan, plus HTTPS on the next port up; needed for the headset view")
    parser.add_argument("--lat", type=float, help="latitude for this run")
    parser.add_argument("--lon", type=float, help="longitude for this run")
    parser.add_argument("--radius", type=float, metavar="MILES", help="radius for this run, in miles")
    parser.add_argument("--version", action="version", version=f"blip {__version__}")
    args = parser.parse_args()

    settings = config.load(args.lat, args.lon, args.radius, args.port)
    port = settings.port
    lan = args.lan or args.https            # HTTPS only matters to other devices, so it implies --lan

    # Local-only by default: listen on this machine alone and answer only to its own name.
    # With --lan the server listens on every interface, and still only answers requests
    # addressed to this machine's own names and addresses.
    allowed, addresses, certificate = ["localhost", "127.0.0.1"], [], None
    if lan:
        host, addresses = socket.gethostname(), lan_addresses()
        allowed += [host, host + ".local", *addresses]
        if args.https:
            certificate = certs.create(["localhost", host, host + ".local"], [*addresses, "127.0.0.1"])

    app = create_app(settings, allowed, certificate.authority_der if certificate else None)
    common = dict(host="0.0.0.0" if lan else "127.0.0.1", log_level="warning", lifespan="off", server_header=False)
    servers = [uvicorn.Server(uvicorn.Config(app, port=port, **common))]
    if certificate:
        # Plain HTTP stays on the usual port; HTTPS is on the next one.
        servers.append(uvicorn.Server(uvicorn.Config(
            app, port=port + 1, ssl_certfile=certificate.cert_file, ssl_keyfile=certificate.key_file, **common)))

    print()
    print(f"  ◉ blip  →  http://localhost:{port}")
    for address in addresses:
        print(f"    on the network  →  http://{address}:{port}")
    if certificate:
        for address in addresses:
            print(f"    headset (VR)    →  https://{address}:{port + 1}")
        print(f"    If the headset doesn't trust the page, install http://<address>:{port}/ca.crt on it.")
    if lan:
        print("    Anyone on the network can view this page and change its location — there is no login.")
    print("    Ctrl+C to stop")
    print(flush=True)

    async def serve() -> None:
        await asyncio.gather(*(server.serve() for server in servers))

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
