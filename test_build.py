import hashlib
import json
import os
import shutil
import struct
import tempfile
import unittest

import build

HERE = os.path.dirname(os.path.abspath(__file__))


def own(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return f.read()


def names(name):
    return build.parse_lines(own(name).splitlines(), strict=True)


NONE = {c: set() for c in build.OPTIONAL}


class Hashing(unittest.TestCase):
    def test_vectors(self):
        rows = [l.split("\t") for l in own("hash_vectors.txt").splitlines() if l.strip()]
        self.assertGreaterEqual(len(rows), 8)
        for name, hexv in rows:
            self.assertEqual("%016x" % build.fnv1a64(name), hexv, name)

    def test_bin_format_sorted_unsigned(self):
        data = build.build_bin({"example.com", "doubleclick.net", "a.org"})
        self.assertEqual(data[:8], b"NOGAMBL1")
        n = struct.unpack(">I", data[8:12])[0]
        self.assertEqual(n, 3)
        self.assertEqual(len(data), 12 + 8 * n)
        hs = list(struct.unpack(">%dQ" % n, data[12:]))
        self.assertEqual(hs, sorted(hs))
        self.assertIn(build.fnv1a64("example.com"), hs)


class Normalize(unittest.TestCase):
    def test_lower_trailing_dot_punycode(self):
        self.assertEqual(build.normalize("  Ads.Example.COM. "), "ads.example.com")
        self.assertEqual(build.normalize("日本語.jp"), "xn--wgv71a119e.jp")
        self.assertEqual(build.normalize("xn--eckwd4c7c.jp"), "xn--eckwd4c7c.jp")

    def test_rejects(self):
        for bad in ["", "localhost", "com", "1.2.3.4", "a b.com", "a..com", "x" * 64 + ".com"]:
            self.assertIsNone(build.normalize(bad), bad)

    def test_dedupe_and_subdomain_drop(self):
        got = build.parse_lines(["# c", "A.example.com", "example.com", "example.com.", "x.y.example.com",
                                 "other.net", "ads.other.net", "!bad", "", "1.2.3.4"])
        self.assertEqual(build.drop_covered(got), {"example.com", "other.net"})
        self.assertEqual(build.drop_covered({"a.co.uk", "co.uk"}), {"co.uk"})
        self.assertEqual(build.drop_covered({"a.co.uk", "b.co.uk"}), {"a.co.uk", "b.co.uk"})

    def test_bad_line_in_our_own_file_is_an_error(self):
        with self.assertRaises(build.BuildError):
            build.parse_lines(["not a domain"], strict=True)


class Split(unittest.TestCase):
    def test_named_names_leave_core_with_their_children(self):
        got = build.split({"casino.com", "lotto.com", "a.tips.com", "b.tips.com", "news.org"},
                          {"lottery": {"lotto.com", "newlotto.jp"}, "fantasy": set(), "info": {"tips.com"}},
                          {"news.org"})
        self.assertEqual(got["core"], {"casino.com"})
        self.assertEqual(got["lottery"], {"lotto.com", "newlotto.jp"})
        self.assertEqual(got["info"], {"tips.com"})
        self.assertEqual(got["fantasy"], set())

    def test_pass_removes_the_name_and_everything_under_it(self):
        got = build.split({"a.scores.com", "casino.com"}, NONE, {"scores.com"})
        self.assertEqual(got["core"], {"casino.com"})

    def test_parent_left_in_core_is_an_error(self):
        with self.assertRaises(build.BuildError):
            build.split({"big.com"}, dict(NONE, lottery={"lotto.big.com"}), set())
        with self.assertRaises(build.BuildError):
            build.split({"big.com"}, NONE, {"shop.big.com"})

    def test_a_name_has_one_category(self):
        with self.assertRaises(build.BuildError):
            build.split(set(), dict(NONE, lottery={"a.com"}, info={"a.com"}), set())


class Everyday(unittest.TestCase):
    def test_listed_name_www_or_parent_fails(self):
        for entry in ("bank.co.jp", "www.bank.co.jp"):
            with self.assertRaises(build.BuildError):
                build.check_everyday({"core": {entry}}, {"bank.co.jp"})
        with self.assertRaises(build.BuildError):
            build.check_everyday({"core": {"docomo.ne.jp"}}, {"mail.docomo.ne.jp"})

    def test_a_listed_child_does_not_count_as_the_parent(self):
        build.check_everyday({"core": {"toto.docomo.ne.jp"}}, {"docomo.ne.jp"})

    def test_at_least_100_names_covering_the_kinds(self):
        e = names("everyday.txt")
        self.assertGreaterEqual(len(e), 100)
        for d in ["google.com", "yahoo.co.jp", "amazon.co.jp", "chase.com", "mufg.jp", "x.com", "nhk.or.jp",
                  "irs.gov", "go.jp", "rakuten.co.jp", "docomo.ne.jp", "mbrace.or.jp", "quitblock.com"]:
            self.assertIn(d, e)


class Guards(unittest.TestCase):
    def lists(self, core=1000, lottery=8):
        return {"core": {"c%d.com" % i for i in range(core)}, "lottery": {"l%d.com" % i for i in range(lottery)},
                "fantasy": {"f.com"}, "info": {"i.com"}}

    def previous(self, core=1000, lottery=8, apps=30):
        return {"lists": {"core": {"count": core}, "lottery": {"count": lottery},
                          "fantasy": {"count": 1}, "info": {"count": 1}}, "apps": {"count": apps}}

    APPS = {"core": ["a%d" % i for i in range(30)], "lottery": [], "fantasy": [], "info": [], "excluded": []}

    def check(self, lists, previous, apps=None):
        build.check_counts(lists, apps or self.APPS, NONE, set(), previous, min_core=500)

    def test_steady_counts_and_first_publication_pass(self):
        self.check(self.lists(), self.previous())
        self.check(self.lists(), None)
        self.check(self.lists(core=850), self.previous())
        self.check(self.lists(core=1250), self.previous())

    def test_sharp_change_of_core_fails(self):
        for core in (700, 1400):
            with self.assertRaises(build.BuildError):
                self.check(self.lists(core=core), self.previous())

    def test_floor_applies_even_the_first_time(self):
        with self.assertRaises(build.BuildError):
            self.check(self.lists(core=400), None)
        with self.assertRaises(build.BuildError):
            self.check(self.lists(), None, dict(self.APPS, core=["a"]))

    def test_small_category_and_apps(self):
        self.check(self.lists(lottery=5), self.previous(lottery=8))  # few names: a small loss is fine
        with self.assertRaises(build.BuildError):
            self.check(self.lists(lottery=10), self.previous(lottery=40))
        with self.assertRaises(build.BuildError):
            self.check(self.lists(), self.previous(apps=60))

    def test_missing_named_entry_fails(self):
        with self.assertRaises(build.BuildError):
            build.check_counts(self.lists(), self.APPS, dict(NONE, lottery={"gone.com"}), set(), None, min_core=500)

    def test_broken_previous_manifest_fails(self):
        with self.assertRaises(build.BuildError):
            self.check(self.lists(), {"lists": {}})
        with self.assertRaises(build.BuildError):
            build.load_previous(os.path.join(HERE, "no-such-file.json"))
        self.assertIsNone(build.load_previous("none"))


class Apps(unittest.TestCase):
    def test_sections(self):
        a = build.parse_apps(own("gambling_apps.txt"))
        self.assertIn("jp.winticket.app", a["core"])
        self.assertIn("com.nttdocomo.android.toto", a["lottery"])
        self.assertIn("com.kalshi.mobile", a["fantasy"])
        self.assertIn("jp.co.netdreamers.netkeiba", a["info"])
        self.assertEqual(a["excluded"], ["net.sp777town.gp.ps*"])
        self.assertEqual(build.app_count(a), 209)

    def test_bad_files(self):
        for bad in ["a.b\n", "[gray]\na.b\n", "[core]\na b\n", "[core]\na.b\n[info]\na.b\n"]:
            with self.assertRaises(build.BuildError):
                build.parse_apps(bad)


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.source = os.path.join(self.tmp, "source.txt")
        with open(self.source, "w") as f:
            f.write("# Version: 1\ncasino.example\nnetkeiba.com\nsub.prizepicks.com\nmundodeportivo.com\n")

    def build(self, sub, *extra):
        out = os.path.join(self.tmp, sub)
        m = build.run(["--source", self.source, "--out", out, "--previous", "none",
                       "--stamp", "2026-12-25T00:00:00Z", "--min-core", "1"] + list(extra))
        return out, m

    def test_outputs_and_same_input_gives_same_bytes(self):
        a, manifest = self.build("a")
        b, _ = self.build("b")
        for name in sorted(os.listdir(a)):
            with open(os.path.join(a, name), "rb") as x, open(os.path.join(b, name), "rb") as y:
                self.assertEqual(x.read(), y.read(), name)
        self.assertLess(manifest["version"], 2 ** 31)
        for cat in build.CATEGORIES:
            with open(os.path.join(a, cat + ".bin"), "rb") as f:
                data = f.read()
            entry = manifest["lists"][cat]
            self.assertEqual(entry["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(entry["count"], struct.unpack(">I", data[8:12])[0])
            with open(os.path.join(a, cat + ".txt"), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("GPL-3.0", text)
            self.assertEqual(build.build_bin(build.parse_lines(text.splitlines())), data)
        with open(os.path.join(a, "core.txt")) as f:
            core = build.parse_lines(f)
        self.assertIn("casino.example", core)
        self.assertNotIn("netkeiba.com", core)
        self.assertNotIn("mundodeportivo.com", core)
        for extra in ("NOTICE.txt", "LICENSE", "manifest.json", "gambling_apps.txt"):
            self.assertTrue(os.path.isfile(os.path.join(a, extra)), extra)

    def test_install_assets(self):
        assets = os.path.join(self.tmp, "assets")
        self.build("c", "--install-assets", assets)
        for name in ["gambling_apps.txt"] + ["blocklists/" + n for n in (
                "core.bin", "lottery.bin", "fantasy.bin", "info.bin", "manifest.json", "everyday.txt",
                "NOTICE.txt", "LICENSE-GPL-3.0.txt")]:
            self.assertTrue(os.path.isfile(os.path.join(assets, name)), name)


if __name__ == "__main__":
    unittest.main()
