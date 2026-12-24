#!/usr/bin/env python3
"""Build NoGamble's block lists, one per category, plus the app list and manifest.json.

Python 3 standard library only. This folder is self-contained: it can be copied as is into a public
repository (see README.md). Hashing and the binary format must stay identical to the app
(app/.../filter/DomainHash.kt and BlocklistFile.kt, magic NOGAMBL1).

  python3 build.py                              fetch the source and write dist/
  python3 build.py --source hagezi.txt          build from a saved copy of the source
  python3 build.py --previous none              first publication (nothing to compare with)
  python3 build.py --install-assets DIR         also copy the result into the app's assets folder

The build fails, and nothing should be published, when a list would block an everyday site or when
the number of entries changes sharply.
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import struct
import sys
import time
import urllib.error
import urllib.request
import encodings.idna  # noqa: F401  (ensures the IDNA codec is available)

HERE = os.path.dirname(os.path.abspath(__file__))
PUBLISHED_MANIFEST = "https://xtv-llc.github.io/nogamble-lists/manifest.json"
USER_AGENT = "nogamble-lists-builder"

CORE = "core"
OPTIONAL = ["lottery", "fantasy", "info"]
CATEGORIES = [CORE] + OPTIONAL
APP_SECTIONS = CATEGORIES + ["excluded"]

# Guards: stop instead of publishing something that would block everything or nothing.
MIN_CORE = 80_000
MIN_CORE_APPS = 20
CORE_MAX_DROP = 0.20
CORE_MAX_GROWTH = 0.30
SMALL_MAX_DROP = 0.30
SMALL_SLACK = 5  # a small list may lose this many entries whatever the percentage

MAGIC = b"NOGAMBL1"
OFFSET = 0xCBF29CE484222325
PRIME = 0x100000001B3
MASK = (1 << 64) - 1


class BuildError(Exception):
    pass


def normalize(raw):
    """The domain in the form that is hashed, or None if unusable (IP address, single label, junk)."""
    s = raw.strip(" \t\r\n")
    if not s or any(c.isspace() for c in s):
        return None
    if not s.isascii():
        try:
            s = s.encode("idna").decode("ascii")
        except (UnicodeError, ValueError):
            return None
    s = "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)
    if s.endswith("."):
        s = s[:-1]
    if not s or len(s) > 253:
        return None
    labels = s.split(".")
    if len(labels) < 2 or any(len(l) == 0 or len(l) > 63 for l in labels):
        return None
    if labels[-1].isdigit():  # IPv4 address (a TLD is never all digits)
        return None
    return s


def fnv1a64(name):
    h = OFFSET
    for b in name.encode("utf-8"):
        h = ((h ^ b) * PRIME) & MASK
    return h


def build_bin(domains):
    ordered = sorted(set(fnv1a64(d) for d in domains))  # unsigned ascending
    return MAGIC + struct.pack(">I", len(ordered)) + b"".join(struct.pack(">Q", h) for h in ordered)


def parse_lines(lines, strict=False):
    """Domains from `domain` lines; `#` comments allowed. With strict, a bad line is an error (our own files)."""
    out = set()
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("!"):
            continue
        n = normalize(line)
        if n is not None:
            out.add(n)
        elif strict:
            raise BuildError("not a usable domain: %r" % line)
    return out


def parents(domain):
    """Parent names with at least two labels."""
    labels = domain.split(".")
    return [".".join(labels[i:]) for i in range(1, len(labels) - 1)]


def covered(domain, names):
    """True when the app, holding `names`, would block `domain`."""
    return domain in names or any(p in names for p in parents(domain))


def drop_covered(domains):
    domains = set(domains)
    return {d for d in domains if not any(p in domains for p in parents(d))}


def split(source, categories, passed):
    """source: every listed domain; categories: {name: set of named domains}; passed: domains to let through.

    Returns {category: set}, core first. A named domain takes everything under it with it.
    """
    source = drop_covered(source)
    named = {n: c for c, names in categories.items() for n in names}
    if len(named) != sum(len(v) for v in categories.values()):
        raise BuildError("a name is in more than one category")
    lists = {c: set() for c in CATEGORIES}
    for d in source | set(named):
        owners = [named[x] for x in [d] + parents(d) if x in named]
        lists[owners[0] if owners else CORE].add(d)
    lists = {c: drop_covered(v) for c, v in lists.items()}

    # A parent left in another list would keep a moved name blocked after its category is turned off.
    for name, cat in named.items():
        for other, entries in lists.items():
            hit = [p for p in [name] + parents(name) if p in entries]
            if other != cat and hit:
                raise BuildError("%s (%s) is still covered by %s in %s" % (name, cat, hit[0], other))

    for cat in lists:
        lists[cat] = {d for d in lists[cat] if not covered(d, passed)}
    for p in sorted(passed):
        if p in named:
            raise BuildError("%s is both passed and in a category" % p)
        for cat, entries in lists.items():
            hit = [x for x in parents(p) if x in entries]
            if hit:
                raise BuildError("cannot pass %s: its parent %s is in %s" % (p, hit[0], cat))
    return lists


def check_everyday(lists, everyday):
    bad = []
    for name in sorted(everyday):
        for d in (name, "www." + name):
            for cat, entries in lists.items():
                if covered(d, entries):
                    bad.append("%s (%s)" % (d, cat))
    if bad:
        raise BuildError("everyday sites would be blocked; add them to pass.txt: %s" % ", ".join(bad))


def parse_apps(text):
    sections = {s: [] for s in APP_SECTIONS}
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            current = line.strip("[]")
            if current not in sections:
                raise BuildError("unknown section in gambling_apps.txt: %s" % line)
            continue
        if current is None or any(c.isspace() for c in line):
            raise BuildError("bad line in gambling_apps.txt: %r" % raw)
        sections[current].append(line)
    names = [n for s in sections.values() for n in s]
    if len(names) != len(set(names)):
        raise BuildError("a package is listed twice in gambling_apps.txt")
    return sections


def app_count(sections):
    return sum(len(sections[c]) for c in CATEGORIES)


def check_counts(lists, apps, categories, passed, previous, min_core=MIN_CORE, min_core_apps=MIN_CORE_APPS):
    n_core = len(lists[CORE])
    if n_core < min_core:
        raise BuildError("core has %d entries, below %d" % (n_core, min_core))
    if len(apps[CORE]) < min_core_apps:
        raise BuildError("core has %d apps, below %d" % (len(apps[CORE]), min_core_apps))
    for cat in OPTIONAL:
        missing = [n for n in categories[cat] if not covered(n, passed) and not covered(n, lists[cat])]
        if missing or not lists[cat]:
            raise BuildError("category %s is missing named entries: %s" % (cat, missing))
    if previous is None:
        return
    old_lists = previous.get("lists") or {}
    for cat in CATEGORIES:
        old = (old_lists.get(cat) or {}).get("count")
        if not isinstance(old, int) or old <= 0:
            raise BuildError("the previous manifest has no count for %s" % cat)
        n = len(lists[cat])
        if cat == CORE:
            if n < old * (1 - CORE_MAX_DROP) or n > old * (1 + CORE_MAX_GROWTH):
                raise BuildError("core count changed sharply: %d -> %d" % (old, n))
        elif n < old * (1 - SMALL_MAX_DROP) and old - n > SMALL_SLACK:
            raise BuildError("%s count dropped: %d -> %d" % (cat, old, n))
    old = (previous.get("apps") or {}).get("count")
    n = app_count(apps)
    if not isinstance(old, int) or old <= 0:
        raise BuildError("the previous manifest has no app count")
    if n < old * (1 - SMALL_MAX_DROP) and old - n > SMALL_SLACK:
        raise BuildError("app count dropped: %d -> %d" % (old, n))


def fetch(url, retries=4, timeout=60):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise
            last = e
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(2 * (i + 1))
    raise BuildError("failed to fetch %s: %s" % (url, last))


def load_previous(where):
    """The manifest published last time. None only when there is none yet; any other problem stops the build."""
    if where == "none":
        return None
    try:
        if where.startswith("https://"):
            return json.loads(fetch(where))
        with open(where, encoding="utf-8") as f:
            return json.load(f)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print("no published manifest yet (404): counts are not compared")
            return None
        raise BuildError("previous manifest: %s" % e)
    except (OSError, ValueError) as e:
        raise BuildError("previous manifest: %s" % e)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def header(name, count, stamp, url):
    return (
        "# NoGamble list: %s\n"
        "# Derived from HaGeZi DNS Blocklists (https://github.com/hagezi/dns-blocklists), GPL-3.0\n"
        "# Source: %s\n"
        "# Modified: merged with NoGamble's additions, split into categories, non-gambling sites removed (see NOTICE.txt)\n"
        "# License: GPL-3.0 (see LICENSE)\n"
        "# Generated: %s\n"
        "# Count: %d\n"
    ) % (name, url, stamp, count)


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)


def run(argv=None, here=HERE):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", help="saved copy of the source list (default: fetch sources.json)")
    ap.add_argument("--out", default=os.path.join(here, "dist"))
    ap.add_argument("--previous", default=PUBLISHED_MANIFEST, help="URL, file or 'none'")
    ap.add_argument("--stamp", help="UTC time to record, YYYY-MM-DDTHH:MM:SSZ (default: now)")
    ap.add_argument("--install-assets", metavar="DIR", help="copy the result into the app's assets folder")
    ap.add_argument("--min-core", type=int, default=MIN_CORE, help=argparse.SUPPRESS)
    ap.add_argument("--min-core-apps", type=int, default=MIN_CORE_APPS, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    def own(name):
        return os.path.join(here, name)

    url = json.loads(read(own("sources.json")))["gambling"]
    if args.source:
        with open(args.source, "rb") as f:
            raw = f.read()
    else:
        raw = fetch(url)
    text = raw.decode("utf-8", errors="replace")
    version_line = next((l.split(":", 1)[1].strip() for l in text.splitlines() if l.startswith("# Version:")), "")

    source = parse_lines(text.splitlines()) | parse_lines(read(own("jp_supplement.txt")).splitlines(), strict=True)
    categories = {c: parse_lines(read(own("category_%s.txt" % c)).splitlines(), strict=True) for c in OPTIONAL}
    passed = parse_lines(read(own("pass.txt")).splitlines(), strict=True)
    everyday = parse_lines(read(own("everyday.txt")).splitlines(), strict=True)
    apps_text = read(own("gambling_apps.txt"))
    apps = parse_apps(apps_text)

    lists = split(source, categories, passed)
    check_everyday(lists, everyday)
    check_counts(lists, apps, categories, passed, load_previous(args.previous), args.min_core, args.min_core_apps)

    now = datetime.datetime.now(datetime.timezone.utc)
    if args.stamp:
        now = datetime.datetime.strptime(args.stamp, "%Y-%m-%dT%H:%M:%SZ")
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    os.makedirs(args.out, exist_ok=True)

    def out(name):
        return os.path.join(args.out, name)

    manifest = {
        "version": int(now.replace(tzinfo=datetime.timezone.utc).timestamp() // 60),  # minutes since 1970; the app reads an Int
        "generated_at": stamp,
        "source": {"url": url, "version": version_line, "sha256": hashlib.sha256(raw).hexdigest()},
        "lists": {},
    }
    for cat in CATEGORIES:
        domains = sorted(lists[cat])
        data = build_bin(domains)
        write(out(cat + ".txt"), (header(cat, len(domains), stamp, url) + "".join(d + "\n" for d in domains)).encode("utf-8"))
        write(out(cat + ".bin"), data)
        manifest["lists"][cat] = {
            "bin": cat + ".bin", "txt": cat + ".txt", "count": len(domains),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        print("%s: %d domains" % (cat, len(domains)))
    apps_bytes = apps_text.encode("utf-8")
    write(out("gambling_apps.txt"), apps_bytes)
    manifest["apps"] = {"file": "gambling_apps.txt", "count": app_count(apps), "sha256": hashlib.sha256(apps_bytes).hexdigest()}
    print("apps: %d (%s)" % (app_count(apps), ", ".join("%s %d" % (c, len(apps[c])) for c in CATEGORIES)))
    write(out("manifest.json"), (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
    write(out("everyday.txt"), "".join(d + "\n" for d in sorted(everyday)).encode("utf-8"))
    for name in ("NOTICE.txt", "LICENSE"):
        shutil.copyfile(own(name), out(name))
    links = "".join('<li><a href="%s.txt">%s.txt</a> / <a href="%s.bin">%s.bin</a> (%d domains)</li>\n'
                    % (c, c, c, c, len(lists[c])) for c in CATEGORIES)
    write(out("index.html"), (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>nogamble-lists</title></head><body><h1>nogamble-lists</h1>"
        "<p>Block lists for NoGamble. Generated %s.</p><ul>%s"
        '<li><a href="gambling_apps.txt">gambling_apps.txt</a></li><li><a href="manifest.json">manifest.json</a></li>'
        '<li><a href="NOTICE.txt">NOTICE.txt</a></li><li><a href="LICENSE">LICENSE</a> (GPL-3.0)</li></ul>'
        "</body></html>\n" % (stamp, links)).encode("utf-8"))

    if args.install_assets:
        lists_dir = os.path.join(args.install_assets, "blocklists")
        os.makedirs(lists_dir, exist_ok=True)
        for cat in CATEGORIES:
            shutil.copyfile(out(cat + ".bin"), os.path.join(lists_dir, cat + ".bin"))
        for name in ("manifest.json", "everyday.txt", "NOTICE.txt"):
            shutil.copyfile(out(name), os.path.join(lists_dir, name))
        shutil.copyfile(out("LICENSE"), os.path.join(lists_dir, "LICENSE-GPL-3.0.txt"))
        shutil.copyfile(out("gambling_apps.txt"), os.path.join(args.install_assets, "gambling_apps.txt"))
    return manifest


def main():
    try:
        run()
    except BuildError as e:
        print("ERROR: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
