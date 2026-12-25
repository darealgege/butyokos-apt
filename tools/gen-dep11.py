#!/usr/bin/env python3
"""DEP-11 (AppStream) catalog generator for the BütyökOS DEV APT repository.

Regenerates, from the pool DEBs referenced by the Packages index:
  - dev/dists/butyokos-dev/main/dep11/Components-amd64.yml (+ .gz)
  - dev/dists/butyokos-dev/main/dep11/icons-{48x48,64x64,128x128}.tar (+ .gz)
and refreshes the matching hash entries (MD5Sum/SHA1/SHA256 + by-hash)
in dev/dists/butyokos-dev/Release.

The catalog starts with a DEP-11 header document carrying the Origin
(matching the Release Origin field). Without it, appstreamcli warns
"No origin found for file ...Components-amd64.yml.gz" and Discover
cannot attribute the components to this repository.

Components are built from each package's AppStream metainfo XML
(usr/share/metainfo/*.xml), merged with translations from its desktop
file. Packages with a desktop file but no metainfo get a minimal
synthesized component and a printed warning. Icons are rendered from
the package's own icons first, then from the butyokos-icon-themes
package (ButyokOS-Dark preferred).

Each component carries the metainfo's project license
(<project_license> -> DEP-11 ProjectLicense) and a release artifact
for the packaged version: synthesized from the Packages stanza
(location, SHA256, download/installed sizes) unless the metainfo
already provides one, in which case the metainfo artifact is kept and
only its missing sizes are filled from the stanza. Without these,
Discover shows "Méret: 0 B" / "Licencek: Ismeretlen".

Usage: python3 tools/gen-dep11.py [--repo-root DIR] [--check]
  --check  generate into a temp dir and only report differences
"""
import argparse
import calendar
import ctypes
import datetime
import gzip
import hashlib
import io
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ORIGIN = "ButyokOS"
SUITE = "butyokos-dev"
ICON_SIZES = (48, 64, 128)
# Public base URL of the dev/ tree; stanza Filename is relative to it.
BASE_URL = "https://darealgege.github.io/butyokos-apt/dev/"
# Debian Architecture -> AppStream artifact platform. Architectures not
# listed here (notably "all") get no platform key.
PLATFORM_BY_ARCH = {"amd64": "x86_64-linux-gnu"}

# ---------------------------------------------------------------- SVG render
_rsvg = ctypes.CDLL("librsvg-2.so.2")
_cairo = ctypes.CDLL("libcairo.so.2")


class _Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double),
                ("width", ctypes.c_double), ("height", ctypes.c_double)]


_rsvg.rsvg_handle_new_from_data.restype = ctypes.c_void_p
_cairo.cairo_image_surface_create.restype = ctypes.c_void_p
_cairo.cairo_create.restype = ctypes.c_void_p


def render_svg(svg_bytes, size):
    err = ctypes.c_void_p()
    h = _rsvg.rsvg_handle_new_from_data(svg_bytes, len(svg_bytes),
                                        ctypes.byref(err))
    if not h:
        raise ValueError("SVG parse failed")
    surf = _cairo.cairo_image_surface_create(0, size, size)  # ARGB32
    ctx = _cairo.cairo_create(ctypes.c_void_p(surf))
    rect = _Rect(0, 0, size, size)
    ok = _rsvg.rsvg_handle_render_document(
        ctypes.c_void_p(h), ctypes.c_void_p(ctx), ctypes.byref(rect),
        ctypes.byref(err))
    if not ok:
        raise ValueError("SVG render failed")
    buf = io.BytesIO()

    def write_cb(_closure, data, length):
        buf.write(ctypes.string_at(data, length))
        return 0

    cb = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_uint)(write_cb)
    _cairo.cairo_surface_write_to_png_stream(
        ctypes.c_void_p(surf), cb, None)
    return buf.getvalue()


def scale_png(png_bytes, size):
    from PIL import Image
    img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    img = img.resize((size, size), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


# ---------------------------------------------------------------- index/DEB
def parse_packages(path):
    pkgs, cur = {}, {}

    def flush():
        if cur.get("Package"):
            pkgs.setdefault(cur["Package"], []).append(dict(cur))

    for line in Path(path).read_text().splitlines():
        if not line:
            flush()
            cur = {}
            continue
        m = re.match(r"^([\w-]+): (.*)$", line)
        if m:
            cur[m.group(1)] = m.group(2)
    flush()
    newest = {}
    for name, stanzas in pkgs.items():
        best = stanzas[0]
        for s in stanzas[1:]:
            r = subprocess.run(["dpkg", "--compare-versions",
                                s["Version"], "gt", best["Version"]])
            if r.returncode == 0:
                best = s
        newest[name] = best
    return newest


def extract_deb(deb_path, dest):
    r = subprocess.run(["dpkg-deb", "-x", str(deb_path), str(dest)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"dpkg-deb -x failed for {deb_path}: {r.stderr}")


# ---------------------------------------------------------------- metadata
def parse_desktop(path):
    data = {}
    section = None
    for raw in Path(path).read_text(errors="replace").splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        if section != "Desktop Entry" or "=" not in line:
            continue
        key, val = line.split("=", 1)
        data[key.strip()] = val.strip()
    return data


def localized(xml_elem, tag):
    """Return {lang: text} for a metainfo element ('C' = default)."""
    out = {}
    for e in xml_elem.findall(tag):
        lang = e.get("{http://www.w3.org/XML/1998/namespace}lang", "C")
        if e.text and e.text.strip():
            out[lang] = e.text.strip()
    return out


def description_paragraphs(comp):
    """{lang: [paragraphs]} from <description><p>."""
    out = {}
    desc = comp.find("description")
    if desc is None:
        return out
    for p in desc.findall("p"):
        lang = p.get("{http://www.w3.org/XML/1998/namespace}lang", "C")
        text = "".join(p.itertext()).strip()
        if text:
            out.setdefault(lang, []).append(text)
    return out


def find_icon(name, icon_dirs):
    """Find icon source bytes for a desktop Icon= name."""
    if not name:
        return None
    if name.startswith("/"):
        return ("path", name)
    for base in icon_dirs:
        for cand in sorted(Path(base).rglob(name + ".svg")):
            return ("svg", cand.read_bytes())
    for base in icon_dirs:
        pngs = sorted(Path(base).rglob(name + ".png"))
        if pngs:
            return ("png", pngs[-1].read_bytes())
    return None


# ---------------------------------------------------------------- YAML emit
def yq(value):
    """YAML scalar: plain when safe, else double-quoted."""
    s = str(value)
    if s and all(c not in s for c in ':#{}[],&*?|<>!%@`"\'') \
            and not s.startswith(("-", "?", " ", ".")) \
            and "\n" not in s:
        return s
    esc = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{esc}"'


def emit_localized(lines, key, values, indent=""):
    if not values:
        return
    lines.append(f"{indent}{key}:")
    order = ["C"] + sorted(k for k in values if k != "C")
    for lang in order:
        if lang in values:
            lines.append(f"{indent}  {lang}: {yq(values[lang])}")


# ------------------------------------------------------- releases/artifacts
def platform_for_arch(arch):
    """AppStream artifact platform for a Debian Architecture, or None."""
    return PLATFORM_BY_ARCH.get((arch or "").strip())


def _int_or_none(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def synthesize_artifact(stanza):
    """Release artifact dict built from a Packages stanza, or None.

    Shape matches `appstreamcli convert --format=yaml` output:
    type/platform/locations/checksum{sha256}/size{download,installed}.
    """
    filename = (stanza.get("Filename") or "").strip()
    if not filename:
        return None
    artifact = {"type": "binary",
                "locations": [BASE_URL + filename],
                "checksum": {}, "size": {}}
    platform = platform_for_arch(stanza.get("Architecture"))
    if platform:
        artifact["platform"] = platform
    sha256 = (stanza.get("SHA256") or "").strip()
    if sha256:
        artifact["checksum"]["sha256"] = sha256
    download = _int_or_none(stanza.get("Size"))
    if download is not None:
        artifact["size"]["download"] = download
    installed_kib = _int_or_none(stanza.get("Installed-Size"))
    if installed_kib is not None:
        artifact["size"]["installed"] = installed_kib * 1024
    return artifact


def _parse_artifact(elem):
    artifact = {"type": elem.get("type", "binary"),
                "locations": [], "checksum": {}, "size": {}}
    if elem.get("platform"):
        artifact["platform"] = elem.get("platform")
    for loc in elem.findall("location"):
        if loc.text and loc.text.strip():
            artifact["locations"].append(loc.text.strip())
    for chk in elem.findall("checksum"):
        if chk.get("type") and chk.text and chk.text.strip():
            artifact["checksum"][chk.get("type")] = chk.text.strip()
    for size in elem.findall("size"):
        value = _int_or_none(size.text)
        if size.get("type") and value is not None:
            artifact["size"][size.get("type")] = value
    return artifact


def _release_timestamp(release_elem):
    date = (release_elem.get("date") or "").strip()
    if not date:
        return None
    try:
        parsed = datetime.date.fromisoformat(date[:10])
    except ValueError:
        return None
    return calendar.timegm(parsed.timetuple())


def parse_metainfo_releases(comp):
    """[{version, timestamp, artifacts}] from <releases>, in file order."""
    releases = []
    rel = comp.find("releases") if comp is not None else None
    if rel is None:
        return releases
    for r in rel.findall("release"):
        version = (r.get("version") or "").strip()
        if not version:
            continue
        artifacts = []
        arts = r.find("artifacts")
        if arts is not None:
            artifacts = [_parse_artifact(a)
                         for a in arts.findall("artifact")]
        releases.append({"version": version,
                         "timestamp": _release_timestamp(r),
                         "artifacts": artifacts})
    return releases


def merge_releases(metainfo_releases, stanza):
    """Attach the stanza artifact to the packaged version's release.

    A metainfo artifact for the packaged version is preserved; only
    its missing sizes are filled from the stanza. When the metainfo
    has no release for the packaged version, one is prepended with
    the synthesized artifact.
    """
    version = stanza["Version"]
    synth = synthesize_artifact(stanza)
    releases = [dict(r, artifacts=[dict(a, size=dict(a["size"]))
                                   for a in r["artifacts"]])
                for r in metainfo_releases]
    for release in releases:
        if release["version"] != version:
            continue
        if release["artifacts"]:
            if synth:
                for artifact in release["artifacts"]:
                    for kind in ("download", "installed"):
                        if kind not in artifact["size"] \
                                and kind in synth["size"]:
                            artifact["size"][kind] = synth["size"][kind]
        elif synth:
            release["artifacts"] = [synth]
        return releases
    releases.insert(0, {"version": version, "timestamp": None,
                        "artifacts": [synth] if synth else []})
    return releases


def emit_releases(lines, releases):
    lines.append("Releases:")
    for release in releases:
        lines.append(f"- version: {yq(release['version'])}")
        if release.get("timestamp") is not None:
            lines.append(f"  unix-timestamp: {release['timestamp']}")
        if not release["artifacts"]:
            continue
        lines.append("  artifacts:")
        for artifact in release["artifacts"]:
            lines.append(f"  - type: {yq(artifact['type'])}")
            if artifact.get("platform"):
                lines.append(f"    platform: {yq(artifact['platform'])}")
            if artifact["locations"]:
                lines.append("    locations:")
                lines += [f"    - {yq(loc)}"
                          for loc in artifact["locations"]]
            if artifact["checksum"]:
                lines.append("    checksum:")
                for algo in sorted(artifact["checksum"]):
                    lines.append(f"      {algo}: "
                                 f"{yq(artifact['checksum'][algo])}")
            if artifact["size"]:
                lines.append("    size:")
                for kind in ("download", "installed"):
                    if kind in artifact["size"]:
                        lines.append(f"      {kind}: "
                                     f"{artifact['size'][kind]}")
                for kind in sorted(artifact["size"]):
                    if kind not in ("download", "installed"):
                        lines.append(f"      {kind}: "
                                     f"{artifact['size'][kind]}")


PUBLIC_BASE = "https://darealgege.github.io/butyokos-apt/"


def png_size(path):
    """(width, height) from the PNG header, or None."""
    with open(path, "rb") as f:
        head = f.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return (int.from_bytes(head[16:20], "big"),
            int.from_bytes(head[20:24], "big"))


def parse_screenshots(comp, root, package, warnings):
    """[{default, caption, url, width, height}] from <screenshots>.

    Only pictures published in this repository are listed, with their
    real size: a link to a missing file would show an empty frame in
    Discover.
    """
    shots = []
    for elem in comp.findall("screenshots/screenshot"):
        url = next((i.text.strip() for i in elem.findall("image")
                    if i.text and i.get("type", "source") == "source"), "")
        if not url:
            continue
        size = None
        if url.startswith(PUBLIC_BASE):
            path = (root / url[len(PUBLIC_BASE):]).resolve()
            if path.is_relative_to(root) and path.is_file():
                size = png_size(path)
        if size is None:
            warnings.append(f"{package}: screenshot not published: {url}")
            continue
        shots.append({"default": elem.get("type") == "default",
                      "caption": localized(elem, "caption"),
                      "url": url, "width": size[0], "height": size[1]})
    if shots and not any(s["default"] for s in shots):
        shots[0]["default"] = True
    return shots


def emit_screenshots(lines, shots):
    if not shots:
        return
    lines.append("Screenshots:")
    for shot in shots:
        lines.append(f"- default: {'true' if shot['default'] else 'false'}")
        emit_localized(lines, "caption", shot["caption"], "  ")
        lines.append("  thumbnails: []")
        lines.append("  source-image:")
        lines.append(f"    url: {yq(shot['url'])}")
        lines.append(f"    width: {shot['width']}")
        lines.append(f"    height: {shot['height']}")
        lines.append("    lang: C")


def build_component(meta_xml, desktop, package, stanza, icon_dirs,
                    warnings, root=None):
    """Return (yaml_doc_str, {size: png_bytes}, component_id)."""
    comp = ET.fromstring(meta_xml) if meta_xml else None
    if comp is not None:
        cid = comp.findtext("id", "").strip()
        ctype = comp.get("type", "desktop-application")
        name = localized(comp, "name")
        summary = localized(comp, "summary")
        desc = description_paragraphs(comp)
        cats = [c.text.strip() for c in comp.findall("categories/category")
                if c.text]
        launch = [l.text.strip() for l in comp.findall("launchable")
                  if l.get("type") == "desktop-id" and l.text]
        urls = {u.get("type"): u.text.strip() for u in comp.findall("url")
                if u.text}
        binaries = [b.text.strip() for b in comp.findall("provides/binary")
                    if b.text]
        developer = comp.findtext("developer/name", "").strip()
        rating = comp.find("content_rating")
        rating_type = rating.get("type") if rating is not None else None
        keywords = {}
        kw = comp.find("keywords")
        if kw is not None:
            for k in kw.findall("keyword"):
                lang = k.get("{http://www.w3.org/XML/1998/namespace}lang",
                             "C")
                if k.text:
                    keywords.setdefault(lang, []).append(k.text.strip())
        project_license = comp.findtext("project_license", "").strip()
        releases = parse_metainfo_releases(comp)
        icon_name = None
        icon_elem = comp.find("icon")
        if icon_elem is not None and icon_elem.text:
            icon_name = icon_elem.text.strip()
    else:
        cid = desktop["__id__"]
        ctype = "desktop-application"
        name, summary, desc, cats = {}, {}, {}, []
        launch, urls, binaries = [], {}, []
        developer, rating_type, keywords, releases = "", None, {}, []
        project_license = ""
        icon_name = None
        warnings.append(f"{package}: desktop file without metainfo "
                        f"({cid}) — synthesized minimal component")

    # desktop file fills gaps (translations, categories, icon, launchable)
    if desktop:
        if "Name" in desktop:
            name.setdefault("C", desktop["Name"])
        for k, v in desktop.items():
            m = re.match(r"Name\[(.+)\]", k)
            if m:
                name.setdefault(m.group(1), v)
            m = re.match(r"Comment\[(.+)\]", k)
            if m:
                summary.setdefault(m.group(1), v)
        if "Comment" in desktop:
            summary.setdefault("C", desktop["Comment"])
        if not cats and desktop.get("Categories"):
            cats = [c for c in desktop["Categories"].split(";") if c]
        if not launch:
            launch = [desktop["__file__"]]
        if not icon_name:
            icon_name = desktop.get("Icon")
        if not keywords:
            for k, v in desktop.items():
                m = re.match(r"Keywords(?:\[(.+)\])?$", k)
                if m:
                    lang = m.group(1) or "C"
                    keywords[lang] = [w for w in v.split(";") if w]
    if not name.get("C"):
        name["C"] = cid
    releases = merge_releases(releases, stanza)

    # icon
    pngs = {}
    found = find_icon(icon_name, icon_dirs) if icon_name else None
    if found and found[0] == "path":
        warnings.append(f"{package}: absolute-path icon {icon_name} "
                        f"— rendered from theme/package search instead")
        found = find_icon(Path(icon_name).stem, icon_dirs)
    if found:
        kind, data = found
        for size in ICON_SIZES:
            try:
                pngs[size] = render_svg(data, size) if kind == "svg" \
                    else scale_png(data, size)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"{package}: icon render {size}px "
                                f"failed: {exc}")
    else:
        warnings.append(f"{package}: no icon found for {icon_name!r}")

    lines = [f"Type: {ctype}", f"ID: {cid}", f"Package: {package}"]
    if project_license:
        lines.append(f"ProjectLicense: {yq(project_license)}")
    emit_localized(lines, "Name", name)
    emit_localized(lines, "Summary", summary)
    if desc:
        lines.append("Description:")
        for lang in ["C"] + sorted(k for k in desc if k != "C"):
            if lang in desc:
                lines.append(f"  {lang}: >-")
                for para in desc[lang]:
                    lines.append(f"    <p>{para}</p>")
    if cats:
        lines.append("Categories:")
        lines += [f"- {yq(c)}" for c in cats]
    if keywords:
        lines.append("Keywords:")
        for lang in ["C"] + sorted(k for k in keywords if k != "C"):
            if lang in keywords:
                lines.append(f"  {lang}:")
                lines += [f"  - {yq(w)}" for w in keywords[lang]]
    if launch:
        lines.append("Launchable:")
        lines.append("  desktop-id:")
        lines += [f"  - {yq(l)}" for l in launch]
    if pngs:
        lines.append("Icon:")
        lines.append("  cached:")
        for size in sorted(pngs):
            lines.append(f"  - name: {cid}.png")
            lines.append(f"    width: {size}")
            lines.append(f"    height: {size}")
    if urls:
        lines.append("Url:")
        for t in sorted(urls):
            lines.append(f"  {t}: {yq(urls[t])}")
    if developer:
        lines.append("Developer:")
        lines.append(f"  name:")
        lines.append(f"    C: {yq(developer)}")
    if rating_type:
        # DEP-11 expects a mapping (system -> attributes); a scalar
        # breaks AppStream's YAML parser and drops the component.
        lines.append("ContentRating:")
        lines.append(f"  {yq(rating_type)}: {{}}")
    if binaries:
        lines.append("Provides:")
        lines.append("  binaries:")
        lines += [f"  - {yq(b)}" for b in binaries]
    if comp is not None and root is not None:
        emit_screenshots(lines, parse_screenshots(comp, root, package,
                                                  warnings))
    emit_releases(lines, releases)
    return "\n".join(lines), pngs, cid


# ------------------------------------------------------- distro component
# PackageKit looks up an operating-system component whose ID matches
# the distro ("No distro component found for hu.butyokai.butyokos"
# without it; the Discover error page then links bug reports to the
# Ubuntu launchpad). No package ships this metainfo, so the catalog
# synthesizes it — the same pattern as the Origin header and the
# minimal components for metainfo-less packages. Content mirrors
# hu.butyokai.butyokos.metainfo.xml (epic 65); keep the two in sync.
OS_ID = "hu.butyokai.butyokos"
OS_NAME = {"C": "BütyökOS"}
OS_SUMMARY = {
    "C": "Kubuntu-based system with an Éjkék interface and native "
         "BütyökAI integration",
    "hu": "Kubuntu alapú rendszer Éjkék felülettel és natív BütyökAI "
          "integrációval",
}
OS_DESCRIPTION = {
    "C": ["BütyökOS is a Kubuntu-based operating system with its own "
          "KDE Plasma look (Éjkék design) and native BütyökAI "
          "integration. System components and applications are "
          "delivered as signed APT updates."],
    "hu": ["A BütyökOS Kubuntu alapú operációs rendszer saját KDE "
           "Plasma megjelenéssel (Éjkék design) és natív BütyökAI "
           "integrációval. A rendszerkomponensek és alkalmazások "
           "aláírt APT-frissítésként érkeznek."],
}
# (version, date) — version MUST match /etc/os-release VERSION_ID on
# the target systems (VM-verified 2026-12-19: VERSION_ID="26.04",
# ID=butyokos); PackageKit compares it for upgrade detection.
OS_RELEASES = [("26.04", "2026-12-19")]


def build_os_component():
    """Return the synthesized operating-system DEP-11 document.

    No Package line and no stanza artifact: the OS component does
    not belong to a single DEB. The stock icon
    distributor-logo-butyokos ships with icon-themes dev31.
    """
    lines = ["Type: operating-system", f"ID: {OS_ID}"]
    emit_localized(lines, "Name", OS_NAME)
    emit_localized(lines, "Summary", OS_SUMMARY)
    lines.append("Description:")
    for lang in ["C"] + sorted(k for k in OS_DESCRIPTION if k != "C"):
        lines.append(f"  {lang}: >-")
        for para in OS_DESCRIPTION[lang]:
            lines.append(f"    <p>{para}</p>")
    lines.append("Icon:")
    lines.append("  stock: distributor-logo-butyokos")
    lines.append("Url:")
    lines.append(f"  homepage: {yq('https://butyokai.hu')}")
    lines.append("Developer:")
    lines.append("  name:")
    lines.append(f"    C: {yq('BütyökOS')}")
    lines.append("Releases:")
    for version, date in OS_RELEASES:
        lines.append(f"- version: {yq(version)}")
        lines.append(f"  date: {yq(date)}")
        lines.append("  type: stable")
    return "\n".join(lines)


# ---------------------------------------------------------------- Release
def update_release(release_path, dist_dir, files):
    """Refresh hash entries for dep11 files; keep everything else intact.

    `files` are paths relative to the dist root (e.g.
    "main/dep11/Components-amd64.yml"), as listed in the Release file.
    """
    text = Path(release_path).read_text()
    hashes = {}
    for rel in files:
        data = (Path(dist_dir) / rel).read_bytes()
        hashes[rel] = {
            "MD5Sum": hashlib.md5(data).hexdigest(),
            "SHA1": hashlib.sha1(data).hexdigest(),
            "SHA256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
        }
    for algo in ("MD5Sum", "SHA1", "SHA256"):
        pattern = re.compile(
            rf"^({algo}:\n)((?: .*\n)+)", re.M)
        m = pattern.search(text)
        if not m:
            raise SystemExit(f"Release: {algo} section not found")
        kept = []
        for line in m.group(2).splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[2] in hashes:
                continue
            kept.append(line)
        for rel in files:
            kept.append(f" {hashes[rel][algo]} {hashes[rel]['size']:>16} "
                        f"{rel}")
        kept.sort(key=lambda l: l.split()[2])
        text = text[:m.start()] + m.group(1) + "\n".join(kept) + "\n" \
            + text[m.end():]
    Path(release_path).write_text(text)
    return hashes


def write_by_hash(dep11_dir, files, hashes):
    byhash = Path(dep11_dir) / "by-hash"
    for algo, sub in (("MD5Sum", "MD5Sum"), ("SHA1", "SHA1"),
                      ("SHA256", "SHA256")):
        d = byhash / sub
        if not d.is_dir():
            continue
        for rel in files:
            name = Path(rel).name
            target = d / hashes[rel][algo]
            shutil.copyfile(Path(dep11_dir) / name, target)


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo-root", default=".",
                    help="apt repo root containing dev/ (default: .)")
    ap.add_argument("--check", action="store_true",
                    help="generate to temp dir, report diffs only")
    args = ap.parse_args()

    root = Path(args.repo_root).resolve()
    dist = root / "dev" / "dists" / SUITE
    packages_file = dist / "main" / "binary-amd64" / "Packages"
    dep11_dir = dist / "main" / "dep11"
    release_path = dist / "Release"
    newest = parse_packages(packages_file)

    warnings = []
    docs = []
    icons = {size: {} for size in ICON_SIZES}
    coverage = []

    work_parent = root / ".dep11-gen-tmp"
    work_parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work_parent) as tmp:
        tmp = Path(tmp)
        # icon theme fallback source
        theme_icons = []
        if "butyokos-icon-themes" in newest:
            tdir = tmp / "icon-themes"
            extract_deb(root / "dev" / newest["butyokos-icon-themes"]
                        ["Filename"], tdir)
            theme_icons = [tdir / "usr/share/icons/ButyokOS-Dark",
                           tdir / "usr/share/icons/ButyokOS-Light",
                           tdir / "usr/share/icons/hicolor"]
            theme_icons = [d for d in theme_icons if d.is_dir()]

        for name in sorted(newest):
            stanza = newest[name]
            dest = tmp / "pkg"
            if dest.exists():
                shutil.rmtree(dest)
            extract_deb(root / "dev" / stanza["Filename"], dest)
            share = dest / "usr/share"
            metas = sorted((share / "metainfo").glob("*.xml")) \
                if (share / "metainfo").is_dir() else []
            desktops = {}
            if (share / "applications").is_dir():
                for dfile in sorted((share / "applications")
                                    .glob("*.desktop")):
                    d = parse_desktop(dfile)
                    d["__file__"] = dfile.name
                    d["__id__"] = dfile.stem
                    desktops[dfile.name] = d
            pkg_icons = [share / "icons"] if (share / "icons").is_dir() \
                else []
            icon_dirs = pkg_icons + theme_icons

            if metas:
                for mfile in metas:
                    meta_xml = mfile.read_bytes()
                    cid = ET.fromstring(meta_xml).findtext("id", "").strip()
                    desktop = desktops.get(cid + ".desktop")
                    if desktop is None and desktops:
                        desktop = next(iter(desktops.values()))
                    doc, pngs, cid = build_component(
                        meta_xml, desktop, name, stanza,
                        icon_dirs, warnings, root)
                    docs.append((cid, doc))
                    for size, data in pngs.items():
                        icons[size][f"{cid}.png"] = data
                    coverage.append((name, stanza["Version"], cid,
                                     "metainfo"))
            elif desktops:
                for dfile, desktop in desktops.items():
                    if desktop.get("NoDisplay", "").lower() == "true":
                        continue
                    doc, pngs, cid = build_component(
                        None, desktop, name, stanza,
                        icon_dirs, warnings)
                    docs.append((cid, doc))
                    for size, data in pngs.items():
                        icons[size][f"{cid}.png"] = data
                    coverage.append((name, stanza["Version"], cid,
                                     "desktop-only"))

    docs.append((OS_ID, build_os_component()))
    coverage.append(("(synthesized)", "-", OS_ID, "operating-system"))

    header = "---\nFile: DEP-11\nVersion: '1.0'\n" f"Origin: {ORIGIN}\n"
    docs.sort(key=lambda d: d[0])
    catalog = header + "".join("---\n" + doc + "\n" for _, doc in docs)

    out_dir = Path(tempfile.mkdtemp()) if args.check else dep11_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    files = []
    yml = out_dir / "Components-amd64.yml"
    yml.write_text(catalog)
    files.append("main/dep11/Components-amd64.yml")
    with open(out_dir / "Components-amd64.yml.gz", "wb") as f:
        with gzip.GzipFile(filename="", mode="wb", fileobj=f,
                           mtime=0) as gz:
            gz.write(catalog.encode())
    files.append("main/dep11/Components-amd64.yml.gz")
    for size in ICON_SIZES:
        tar_path = out_dir / f"icons-{size}x{size}.tar"
        with tarfile.open(tar_path, "w") as tar:
            for iname in sorted(icons[size]):
                data = icons[size][iname]
                info = tarfile.TarInfo(f"./{iname}")
                info.size = len(data)
                info.mtime = 0
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mode = 0o644
                tar.addfile(info, io.BytesIO(data))
        files.append(f"main/dep11/icons-{size}x{size}.tar")
        with open(str(tar_path) + ".gz", "wb") as f:
            with gzip.GzipFile(filename="", mode="wb", fileobj=f,
                               mtime=0) as gz:
                gz.write(tar_path.read_bytes())
        files.append(f"main/dep11/icons-{size}x{size}.tar.gz")

    if args.check:
        for rel in files:
            name = Path(rel).name
            old = dep11_dir / name
            new = out_dir / name
            same = old.is_file() and old.read_bytes() == new.read_bytes()
            print(f"{'SAME' if same else 'DIFF'}  {rel}")
        print(f"(generated in {out_dir})")
    else:
        hashes = update_release(release_path, dist, files)
        write_by_hash(dep11_dir, files, hashes)

    print(f"\nComponents: {len(docs)}")
    for pkg, ver, cid, kind in coverage:
        print(f"  {pkg} {ver} -> {cid} [{kind}]")
    if warnings:
        print("\nWarnings:")
        for w in warnings:
            print(f"  ! {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
