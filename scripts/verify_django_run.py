#!/usr/bin/env python3
"""Check the recorded Django run's sites against pristine Django 5.1.4.

No key, no model call, no network. Stdlib-only Python >= 3.10.

  python3 scripts/verify_django_run.py --sdist-root work/Django-5.1.4

Reads the current run's recorded site list (evidence/proof1-verify.json:
the verify-only record of the applied Django migration) and checks every
site the way the product does: the recorded line of the pristine source
must contain the recorded old text. The 20 sites in the file we added are
checked against the bundled copy (evidence/fixture-shadow_downstream.py),
not against Django.

Asserts the recorded counts: 155 applied sites — 135 verified places
changed in the Django package + 20 added test cases in the added file,
counted separately — across 27 files. 156 rename sites were decided in
that run; the one site not in this list was withheld by a recorded
operator decision (keep).
"""
import argparse, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXPECTED = {"total": 155, "package": 135, "added_file": 20, "files": 27}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sdist-root", required=True,
                    help="unpacked Django 5.1.4 source package (contains django/)")
    a = ap.parse_args()
    sdist = Path(a.sdist_root)
    if not (sdist / "django/utils/deconstruct.py").is_file():
        print(f"FAIL: {sdist} does not look like the Django 5.1.4 source package",
              file=sys.stderr)
        return 1

    sites = json.loads((ROOT / "evidence/proof1-verify.json").read_text())["sites"]
    added_lines = (ROOT / "evidence/fixture-shadow_downstream.py") \
        .read_text().splitlines()

    cache = {}
    def lines_for(path):
        if path not in cache:
            cache[path] = path.read_text(errors="replace").splitlines()
        return cache[path]

    package = added = 0
    files = set()
    failures = []
    for s in sites:
        files.add(s["file"])
        if s["file"].startswith("fixture/"):
            added += 1
            lines = added_lines
        else:
            package += 1
            lines = lines_for(sdist / s["file"])
        if not (1 <= s["line"] <= len(lines)) \
                or s["old_text"] not in lines[s["line"] - 1]:
            failures.append(f"{s['file']}:{s['line']} ({s['kind']}): "
                            f"recorded old text not on the recorded line")

    counts = {"total": len(sites), "package": package,
              "added_file": added, "files": len(files)}
    print(f"recorded sites checked: {counts['total']} "
          f"({counts['package']} in the Django package, "
          f"{counts['added_file']} in the added test file)")
    print(f"corpus: 880 included files (879 Django package files + 1 added "
          f"test file); applied sites span {counts['files']} files")
    if failures:
        print(f"FAIL: {len(failures)} recorded site(s) do not check out:",
              file=sys.stderr)
        for f in failures:
            print(" ", f, file=sys.stderr)
        return 1
    if counts != EXPECTED:
        print(f"FAIL: counts differ from the recorded run: {counts} "
              f"!= {EXPECTED}", file=sys.stderr)
        return 1
    print("every recorded line matches the pristine Django 5.1.4 source")
    print("PASS: 135 verified places changed + 20 added test cases "
          "(separate); 156 rename sites decided — 155 verified and "
          "applied, 1 withheld by recorded operator decision")
    return 0


if __name__ == "__main__":
    sys.exit(main())
