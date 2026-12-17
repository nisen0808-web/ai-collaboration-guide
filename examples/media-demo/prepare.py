"""Copy the offline demo and a locally installed GSAP into a new directory."""

import argparse
import sys
from pathlib import Path
from shutil import copyfileobj

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "subscription"))
from resource_inventory import gsap_asset  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new demo directory")
    args = parser.parse_args()
    library = gsap_asset()
    if not library:
        parser.error("Check AI_TEAM_RESOURCES and the local GSAP installation.")

    sources = (
        Path(__file__).with_name("index.html"),
        library,
    )
    for source in sources:
        if source.is_symlink() or not source.is_file():
            parser.error("Check the local demo source files.")

    try:
        args.destination.mkdir(parents=True, exist_ok=False)
        for source in sources:
            with source.open("rb") as src, (args.destination / source.name).open("xb") as dst:
                copyfileobj(src, dst)
    except OSError:
        parser.error("Use a new, writable directory. Check for a partial copy before retrying.")


if __name__ == "__main__":
    main()
