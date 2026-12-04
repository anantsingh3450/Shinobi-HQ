"""Mask the live ping value in every log file that holds it, in place.

Covers BOTH log trees:
  C:\\Hokage\\hokage_brain\\logs   - the rotating handler's files
  <repo>\\logs                    - the launcher's stderr capture, and this
                                    tree is inside OneDrive, so every one of
                                    these files has been synced to a cloud
                                    account.

.env is skipped: that is where the value belongs.

SAME-LENGTH, IN PLACE, NO BACKUP, NO COPY.
  - Same length, because one of these files may be open for append right
    now and shifting bytes under a live handler is how a log gets a hole in
    it.
  - No backup, because a backup of a redaction still contains the
    credential. The point is fewer copies, not more.

The value is read from .env to compare against and is never printed, never
written anywhere, and never put into a filename.
"""
import io
import sys
from pathlib import Path

REPO = Path(r"C:\Users\anant\OneDrive\Documents\AI PROJECT\AI COMMAND CENTRE\Hokage")
TREES = (Path(r"C:\Hokage\hokage_brain\logs"), REPO / "logs")
MASK = b"<REDACTED>"


def live_value() -> str:
    for line in io.open(REPO / ".env", encoding="utf-8-sig", errors="replace"):
        line = line.strip()
        if line.startswith("HOKAGE_DEADMAN_URL="):
            return line.partition("=")[2].strip().strip('"').strip("'")
    return ""


def padded(needle: bytes, keep_prefix: bytes = b"") -> bytes:
    """`keep_prefix` + MASK, space-padded to exactly len(needle)."""
    body = keep_prefix + MASK
    assert len(body) <= len(needle), (len(body), len(needle))
    return body + b" " * (len(needle) - len(body))


def scrub(path: Path, needles: list[tuple[bytes, bytes]], apply: bool) -> int:
    changed = 0
    with io.open(path, "r+b") as fh:
        offset = 0
        for raw in fh:
            length = len(raw)
            new = raw
            for needle, replacement in needles:
                if needle in new:
                    new = new.replace(needle, replacement)
            if new != raw:
                assert len(new) == length, "length must not change"
                changed += 1
                if apply:
                    here = fh.tell()
                    fh.seek(offset)
                    fh.write(new)
                    fh.flush()
                    fh.seek(here)
            offset += length
    return changed


def main() -> int:
    apply = "--apply" in sys.argv
    url = live_value()
    if not url:
        print("HOKAGE_DEADMAN_URL is not set; nothing to scrub.")
        return 0

    host = url.split("//")[-1].split("/")[0]
    path = "/" + url.split(host, 1)[-1].strip("/")
    if len(path.strip("/")) < 8:
        print("the configured path is too short to mask safely; refusing.")
        return 1

    # Longest first: the full URL before the bare path it contains.
    needles = [
        (url.encode(), padded(url.encode(), f"https://{host}/".encode())),
        (path.encode(), padded(path.encode(), b"/")),
    ]

    total = 0
    for tree in TREES:
        if not tree.is_dir():
            continue
        print(f"{tree}:")
        hit = False
        for p in sorted(tree.iterdir()):
            if not p.is_file():
                continue
            try:
                changed = scrub(p, needles, apply)
            except Exception as exc:
                print(f"   {p.name}: SKIPPED ({type(exc).__name__})")
                continue
            if changed:
                hit = True
                total += changed
                print(f"   {p.name}: {changed} line(s) "
                      f"{'masked' if apply else 'would be masked'}")
        if not hit:
            print("   clean")
    print(f"{'APPLIED' if apply else 'DRY RUN'}: {total} line(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
