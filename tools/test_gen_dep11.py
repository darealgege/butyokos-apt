#!/usr/bin/env python3
"""Unit tests for gen-dep11.py license/artifact logic.

Covers the 2026-12-18 Discover finding ("Méret: 0 B",
"Licencek: Ismeretlen"): ProjectLicense emission from
<project_license>, release-artifact synthesis from the Packages
stanza, platform handling, and preservation of metainfo artifacts
with size fill-in.

Run: python3 tools/test_gen_dep11.py
"""
import importlib.util
import tempfile
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "gen_dep11", Path(__file__).with_name("gen-dep11.py"))
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

COMPANION_STANZA = {
    "Package": "butyokos-companion",
    "Version": "27~dev3.6+plasma+scrollbar5+admin9+trayicon6"
               "+lockfix5+appstream2",
    "Architecture": "amd64",
    "Filename": "pool/main/b/butyokos-companion/butyokos-companion_"
                "27~dev3.6+plasma+scrollbar5+admin9+trayicon6"
                "+lockfix5+appstream2_amd64.deb",
    "Size": "1155388",
    "Installed-Size": "2029",
    "SHA256": "679d6885abeb032a2cfe4227603408e4d2d8252fbbdda2671eb7dccc0d7f5082",
}

METAINFO = b"""<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>hu.butyokai.companion</id>
  <name>B\xc3\xbcty\xc3\xb6k Companion</name>
  <summary>Device pairing, account and workspace for B\xc3\xbcty\xc3\xb6kOS</summary>
  <metadata_license>CC0-1.0</metadata_license>
  <project_license>LicenseRef-Proprietary</project_license>
</component>
"""

METAINFO_NO_LICENSE = METAINFO.replace(
    b"  <project_license>LicenseRef-Proprietary</project_license>\n", b"")

METAINFO_WITH_ARTIFACT = b"""<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>hu.example.sample</id>
  <name>Sample</name>
  <summary>Sample app</summary>
  <metadata_license>CC0-1.0</metadata_license>
  <project_license>GPL-3.0-or-later</project_license>
  <releases>
    <release version="1.2.3" date="2026-12-18">
      <artifacts>
        <artifact type="binary" platform="x86_64-linux-gnu">
          <location>https://example.invalid/pool/sample_1.2.3_amd64.deb</location>
          <checksum type="sha256">aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa</checksum>
        </artifact>
      </artifacts>
    </release>
  </releases>
</component>
"""

SAMPLE_STANZA = {
    "Package": "sample",
    "Version": "1.2.3",
    "Architecture": "amd64",
    "Filename": "pool/main/s/sample/sample_1.2.3_amd64.deb",
    "Size": "5000",
    "Installed-Size": "10",
    "SHA256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
}


def build(meta_xml, stanza, desktop=None):
    warnings = []
    doc, _pngs, _cid = gen.build_component(
        meta_xml, desktop, stanza["Package"], stanza, [], warnings)
    return doc


class LicenseTests(unittest.TestCase):
    def test_project_license_emitted(self):
        doc = build(METAINFO, COMPANION_STANZA)
        self.assertIn("ProjectLicense: LicenseRef-Proprietary", doc)

    def test_no_license_line_when_metainfo_lacks_it(self):
        doc = build(METAINFO_NO_LICENSE, COMPANION_STANZA)
        self.assertNotIn("ProjectLicense", doc)


class ArtifactSynthesisTests(unittest.TestCase):
    def test_amd64_artifact_fields(self):
        artifact = gen.synthesize_artifact(COMPANION_STANZA)
        self.assertEqual(artifact["type"], "binary")
        self.assertEqual(artifact["platform"], "x86_64-linux-gnu")
        self.assertEqual(
            artifact["locations"],
            ["https://darealgege.github.io/butyokos-apt/dev/"
             + COMPANION_STANZA["Filename"]])
        self.assertEqual(artifact["checksum"]["sha256"],
                         COMPANION_STANZA["SHA256"])
        self.assertEqual(artifact["size"]["download"], 1155388)
        self.assertEqual(artifact["size"]["installed"], 2029 * 1024)

    def test_all_arch_has_no_platform(self):
        stanza = dict(COMPANION_STANZA, Architecture="all")
        artifact = gen.synthesize_artifact(stanza)
        self.assertNotIn("platform", artifact)

    def test_missing_installed_size_omits_installed(self):
        stanza = dict(COMPANION_STANZA)
        del stanza["Installed-Size"]
        artifact = gen.synthesize_artifact(stanza)
        self.assertEqual(artifact["size"], {"download": 1155388})

    def test_no_filename_no_artifact(self):
        stanza = dict(COMPANION_STANZA)
        del stanza["Filename"]
        self.assertIsNone(gen.synthesize_artifact(stanza))

    def test_component_yaml_carries_artifact(self):
        doc = build(METAINFO, COMPANION_STANZA)
        self.assertIn(
            f"- version: {COMPANION_STANZA['Version']}", doc)
        self.assertIn("  artifacts:\n  - type: binary", doc)
        self.assertIn("    platform: x86_64-linux-gnu", doc)
        self.assertIn("      download: 1155388", doc)
        self.assertIn(f"      installed: {2029 * 1024}", doc)
        self.assertIn(
            f"      sha256: {COMPANION_STANZA['SHA256']}", doc)


class MetainfoArtifactPreservationTests(unittest.TestCase):
    def test_artifact_preserved_sizes_filled(self):
        doc = build(METAINFO_WITH_ARTIFACT, SAMPLE_STANZA)
        # metainfo location/checksum kept, stanza values not substituted
        self.assertIn(
            "https://example.invalid/pool/sample_1.2.3_amd64.deb", doc)
        self.assertIn("sha256: " + "a" * 64, doc)
        self.assertNotIn("b" * 64, doc)
        # missing sizes filled from the stanza
        self.assertIn("      download: 5000", doc)
        self.assertIn("      installed: 10240", doc)
        # exactly one artifact (no synthesized duplicate appended)
        self.assertEqual(doc.count("- type: binary"), 1)

    def test_existing_sizes_not_overwritten(self):
        meta = METAINFO_WITH_ARTIFACT.replace(
            b"</artifact>",
            b'<size type="download">4242</size></artifact>')
        doc = build(meta, SAMPLE_STANZA)
        self.assertIn("      download: 4242", doc)
        self.assertNotIn("      download: 5000", doc)
        # installed still filled from stanza
        self.assertIn("      installed: 10240", doc)

    def test_release_date_preserved_as_unix_timestamp(self):
        doc = build(METAINFO_WITH_ARTIFACT, SAMPLE_STANZA)
        # 2026-12-18T00:00:00Z
        self.assertIn("  unix-timestamp: 1797552000", doc)

    def test_stanza_release_added_when_versions_differ(self):
        stanza = dict(SAMPLE_STANZA, Version="1.2.4",
                      Filename="pool/main/s/sample/sample_1.2.4_amd64.deb")
        doc = build(METAINFO_WITH_ARTIFACT, stanza)
        self.assertIn("- version: 1.2.4", doc)
        self.assertIn("- version: 1.2.3", doc)
        # synthesized artifact belongs to the packaged version
        self.assertIn(
            "https://darealgege.github.io/butyokos-apt/dev/"
            "pool/main/s/sample/sample_1.2.4_amd64.deb", doc)


class DesktopOnlyTests(unittest.TestCase):
    def test_desktop_only_gets_artifact_without_license(self):
        desktop = {"__id__": "hu.example.desktoponly",
                   "__file__": "hu.example.desktoponly.desktop",
                   "Name": "Desktop Only"}
        doc = build(None, SAMPLE_STANZA, desktop=desktop)
        self.assertNotIn("ProjectLicense", doc)
        self.assertIn("  artifacts:\n  - type: binary", doc)
        self.assertIn("      download: 5000", doc)


class OsComponentTests(unittest.TestCase):
    """Epic 65: synthesized operating-system (distro) component."""

    def test_type_and_id(self):
        doc = gen.build_os_component()
        self.assertIn("Type: operating-system", doc)
        self.assertIn(f"ID: {gen.OS_ID}", doc)

    def test_no_package_or_artifact(self):
        doc = gen.build_os_component()
        self.assertNotIn("\nPackage:", doc)
        self.assertNotIn("artifacts:", doc)

    def test_release_matches_os_releases(self):
        doc = gen.build_os_component()
        version, date = gen.OS_RELEASES[0]
        self.assertIn(f"- version: {version}", doc)
        self.assertIn(f"  date: {date}", doc)
        self.assertIn("  type: stable", doc)

    def test_localized_summary_and_stock_icon(self):
        doc = gen.build_os_component()
        self.assertIn("Summary:", doc)
        self.assertIn("Kubuntu alapú rendszer", doc)
        self.assertIn("  stock: distributor-logo-butyokos", doc)


class ScreenshotTests(unittest.TestCase):
    XML = METAINFO.replace(b"</component>", b"""  <screenshots>
    <screenshot type="default"><caption>Window</caption>
      <caption xml:lang="hu">Ablak</caption>
      <image type="source">https://darealgege.github.io/butyokos-apt/screenshots/a.png</image></screenshot>
    <screenshot><image>https://darealgege.github.io/butyokos-apt/screenshots/none.png</image></screenshot>
    <screenshot><image>https://darealgege.github.io/butyokos-apt/../a.png</image></screenshot>
  </screenshots>
</component>""")

    def test_only_published_pictures_with_real_size(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve() / "repo"
            (root / "screenshots").mkdir(parents=True)
            png = (b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR"
                   + (1280).to_bytes(4, "big") + (720).to_bytes(4, "big"))
            (root / "screenshots/a.png").write_bytes(png)
            (root.parent / "a.png").write_bytes(png)
            warnings = []
            doc, _p, _c = gen.build_component(
                self.XML, None, "sample", COMPANION_STANZA, [], warnings, root)
        self.assertEqual(doc.count("source-image:"), 1)
        self.assertIn("screenshots/a.png", doc)
        self.assertIn("    width: 1280\n    height: 720", doc)
        self.assertIn("    hu: Ablak", doc)
        self.assertEqual(
            sum("screenshot not published" in w for w in warnings), 2)

    def test_no_section_without_pictures(self):
        self.assertNotIn("Screenshots:", build(METAINFO, COMPANION_STANZA))


if __name__ == "__main__":
    unittest.main(verbosity=2)
