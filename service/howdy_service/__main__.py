import argparse
import sys

from gi.repository import Gio

from .service import Service


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="howdy_service")
    parser.add_argument("--session", action="store_true",
                        help="own the name on the session bus with a fake backend (development)")
    args = parser.parse_args(argv)
    bus = Gio.BusType.SESSION if args.session else Gio.BusType.SYSTEM
    Service(bus, dev=args.session).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
