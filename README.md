# nogamble-lists

Block lists for the Android app NoGamble, which helps people stay away from gambling. Rebuilt daily
and published with GitHub Pages at https://xtv-llc.github.io/nogamble-lists/. This repository holds only the list builder
and its data, no app code. Python 3 standard library only.

The lists derive from [HaGeZi DNS Blocklists](https://github.com/hagezi/dns-blocklists) ("Gambling", medium) and are
licensed under GPL-3.0 (see `LICENSE` and `NOTICE.txt`).

## Files

| File | Content |
|---|---|
| `sources.json` | URL of the source list |
| `jp_supplement.txt` | Japanese sites that were not in the source (always core unless a category names them) |
| `category_lottery.txt` / `category_fantasy.txt` / `category_info.txt` | Names taken out of core into that category (or added to it), each with where it was confirmed |
| `pass.txt` | Names in the source that are not gambling; removed from every list |
| `everyday.txt` | Everyday sites. If any list would block one, the build fails |
| `gambling_apps.txt` | Android package names by section (`core`, `lottery`, `fantasy`, `info`, `excluded`) |
| `.github/workflows/build.yml` | The daily GitHub Actions job |

## Build

    python3 -m unittest
    python3 build.py                                   # writes dist/
    python3 build.py --source saved.txt --previous none --stamp 2026-12-25T00:00:00Z

The same source, data and `--stamp` give the same bytes.

Output: `core|lottery|fantasy|info` as `.txt` (preferred form for modification) and `.bin`, `gambling_apps.txt`,
`manifest.json` (version, source version and SHA-256, per-list count and SHA-256), `everyday.txt`, `NOTICE.txt`,
`LICENSE`, `index.html`. Binary format: `NOGAMBL1`, uint32 big-endian count, then sorted unique unsigned 64-bit
big-endian FNV-1a hashes of the domain names (test vectors in `hash_vectors.txt`).

## The build stops when

- a list would block a name in `everyday.txt` (with or without `www.`),
- core has fewer than 80,000 names or fewer than 20 apps,
- core shrank by more than 20% or grew by more than 30% against the published `manifest.json`,
- another category lost more than 30% and more than 5 names, or a named entry is missing,
- a moved or passed name is still covered by a parent in another list,
- the published manifest cannot be read (only "404, nothing published yet" is accepted).

## Copy into the app

`python3 build.py --install-assets <app repository>/app/src/main/assets` copies the result into the app.
Run it with `--stamp` set to a time before the published `generated_at`: when the bundled version is newer than the published
one, the app does not download until the next daily build.
