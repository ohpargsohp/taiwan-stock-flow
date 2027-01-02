"""內建 SBOM（Software Bill of Materials）掃描與報表產出工具。

自動掃描本專案的直接／遞移 Python 套件、開發與建置工具，以及各工具與執行環境內嵌的
次級元件（PEP 770 內嵌 SBOM、_vendor/vendor.txt 內建套件、C 原生函式庫與共享庫），
同時產出：
  1. 標準 CycloneDX 1.5 JSON（機器可讀，含巢狀內部元件與依賴圖）
  2. 給人看與稽核用的 Excel 報表（.xlsx，含總覽、全部元件、內部與嵌套 SBOM、依賴樹）
  3. Markdown 摘要（供 GitHub Release 附註使用）

用法：
    python sbom.py                              # 預設輸出至 dist/
    python sbom.py --version v1.4.0             # 指定發布版本號
    python sbom.py --out-dir dist --prefix taiwan-stock-flow-v1.4.0
"""

from __future__ import annotations

import argparse
import importlib.metadata as md
import json
import platform
import re
import sqlite3
import ssl
import subprocess
import sys
import uuid
import xml.parsers.expat as pyexpat
import zlib
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

PROJECT_NAME = "taiwan-stock-flow"
PROJECT_URL = "https://github.com/ohpargsohp/taiwan-stock-flow"
PROJECT_LICENSE = "MIT"
TW_TZ = timezone(timedelta(hours=8))

_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_PIN_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*([^\s;#]+)")
_SHARED_LIB_NAME_RE = re.compile(
    r"^(lib[A-Za-z0-9_+-]+?)(?:[-.](?:[0-9]+(?:\.[0-9]+)*|[0-9a-f]{6,}))*\.(?:so|dll|dylib)(?:\.[0-9]+)*$",
    re.IGNORECASE,
)

# 常見授權正規化對照
_LICENSE_ALIASES = {
    "mit license": "MIT",
    "mit": "MIT",
    "apache software license": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "apache-2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "bsd license": "BSD-3-Clause",
    "bsd-3-clause": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "bsd-2-clause": "BSD-2-Clause",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "mpl-2.0": "MPL-2.0",
    "python software foundation license": "PSF-2.0",
    "psf-2.0": "PSF-2.0",
    "isc license (iscl)": "ISC",
    "isc": "ISC",
    "zlib": "Zlib",
    "public domain": "Public-Domain",
}

_COPYLEFT_KEYWORDS = ("gpl", "agpl", "lgpl", "cc-by-sa")


def normalize_pkg_name(name: str) -> str:
    """依 PEP 503 正規化 Python 套件名稱（小寫、連續 -/_/. 轉單一 -）。"""
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


def make_purl(ecosystem: str, name: str, version: str) -> str:
    eco = ecosystem.lower()
    pkg = normalize_pkg_name(name) if eco == "pypi" else name.strip().lower()
    return f"pkg:{eco}/{pkg}@{version}" if version else f"pkg:{eco}/{pkg}"


def _normalize_license_text(raw: str | None) -> str | None:
    if not raw:
        return None
    text = raw.strip()
    if not text or text.upper() == "UNKNOWN":
        return None
    # 多行全文授權（常見於舊式 setup.py）不直接塞進欄位，交由文字特徵推斷
    if "\n" in text or len(text) > 90:
        return _infer_license_from_body(text)
    low = text.lower()
    if low in _LICENSE_ALIASES:
        return _LICENSE_ALIASES[low]
    return text


def _infer_license_from_body(text: str) -> str | None:
    head = text[:8000].lower()
    if "permission is hereby granted, free of charge" in head or "mit license" in head:
        return "MIT"
    if "apache license" in head and "version 2.0" in head:
        return "Apache-2.0"
    if "mozilla public license" in head and "2.0" in head:
        return "MPL-2.0"
    if (
        "isc license" in head
        or "permission to use, copy, modify, and distribute this software for any" in head
        or "permission to use, copy, modify, and/or distribute this software" in head
    ):
        return "ISC"
    if "python software foundation" in head or "psf license" in head:
        return "PSF-2.0"
    if "redistribution and use in source and binary forms" in head:
        if "neither the name of" in head:
            return "BSD-3-Clause"
        return "BSD-2-Clause"
    if "gnu lesser general public license" in head:
        return "LGPL"
    if "gnu general public license" in head:
        return "GPL"
    return None


def extract_license(dist: md.Distribution) -> tuple[str, str]:
    """回傳 (license_id, license_source)。依 PEP 639 -> License -> Classifier -> LICENSE 檔順序偵測。"""
    meta = dist.metadata
    expr = meta.get("License-Expression")
    if expr and expr.strip():
        return expr.strip(), "metadata:License-Expression"

    lic = _normalize_license_text(meta.get("License"))
    if lic:
        return lic, "metadata:License"

    classifiers = meta.get_all("Classifier") or []
    lic_cls = []
    for c in classifiers:
        if c.startswith("License ::"):
            part = c.split("::")[-1].strip()
            norm = _normalize_license_text(part) or part
            if norm and norm not in lic_cls:
                lic_cls.append(norm)
    if lic_cls:
        return " / ".join(lic_cls), "metadata:Classifier"

    for f in dist.files or []:
        f_str = str(f).replace("\\", "/")
        base = Path(f_str).name.lower()
        if "_vendor/" in f_str:
            continue
        if base.startswith(("license", "copying")):
            try:
                content = Path(dist.locate_file(f)).read_text(encoding="utf-8", errors="ignore")
                inferred = _infer_license_from_body(content)
                if inferred:
                    return inferred, f"file:{f_str}"
            except OSError:
                continue

    return "UNKNOWN", "unresolved"


def extract_homepage(dist: md.Distribution) -> str:
    meta = dist.metadata
    hp = meta.get("Home-page")
    if hp and hp.strip() and hp.strip().upper() != "UNKNOWN":
        return hp.strip()
    for entry in meta.get_all("Project-URL") or []:
        if "," in entry:
            label, url = entry.split(",", 1)
            if label.strip().lower() in ("homepage", "repository", "source", "source code", "github"):
                return url.strip()
    for entry in meta.get_all("Project-URL") or []:
        if "," in entry:
            return entry.split(",", 1)[1].strip()
    return ""


def parse_requirements_file(path: Path) -> dict[str, str]:
    """解析 requirements*.txt，回傳 {normalized_name: raw_specifier_line}。"""
    if not path.exists():
        return {}
    reqs: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = _REQ_NAME_RE.match(line)
        if m:
            reqs[normalize_pkg_name(m.group(1))] = line
    return reqs


def _parse_requires_dist(dist: md.Distribution) -> list[tuple[str, str]]:
    """取出非 extra 條件的直接依賴 [(normalized_dep_name, raw_req_str)]。"""
    deps: list[tuple[str, str]] = []
    seen: set[str] = set()
    for req in dist.requires or []:
        if "extra ==" in req or "extra==" in req:
            continue
        spec_part = req.split(";", 1)[0].strip()
        m = _REQ_NAME_RE.match(spec_part)
        if not m:
            continue
        dep_norm = normalize_pkg_name(m.group(1))
        if dep_norm not in seen:
            seen.add(dep_norm)
            deps.append((dep_norm, spec_part))
    return deps


def parse_embedded_sbom_json(data: dict, source_path: str, parent_name: str, parent_version: str) -> list[dict]:
    """解析 CycloneDX JSON 或 SPDX JSON 內嵌 SBOM，回傳正規化的內部元件清單。"""
    items: list[dict] = []

    if data.get("bomFormat") == "CycloneDX":
        def walk_cdx(comps: list[dict]):
            for c in comps:
                name = c.get("name")
                if not name:
                    continue
                ver = str(c.get("version") or "")
                purl = c.get("purl") or make_purl("generic", name, ver)
                lics = []
                for entry in c.get("licenses") or []:
                    if isinstance(entry, dict):
                        if "expression" in entry:
                            lics.append(entry["expression"])
                        elif "license" in entry and isinstance(entry["license"], dict):
                            lid = entry["license"].get("id") or entry["license"].get("name")
                            if lid:
                                lics.append(lid)
                items.append({
                    "parent_name": parent_name,
                    "parent_version": parent_version,
                    "internal_type": "PEP 770 Embedded SBOM (CycloneDX)",
                    "name": name,
                    "version": ver or "unknown",
                    "license": " / ".join(lics) if lics else "UNKNOWN",
                    "purl": purl,
                    "source": source_path,
                    "component_type": c.get("type") or "library",
                })
                if c.get("components"):
                    walk_cdx(c["components"])

        walk_cdx(data.get("components") or [])

    elif "spdxVersion" in data:
        for pkg in data.get("packages") or []:
            name = pkg.get("name")
            if not name:
                continue
            ver = str(pkg.get("versionInfo") or "")
            lic = pkg.get("licenseConcluded") or pkg.get("licenseDeclared") or "UNKNOWN"
            if lic in ("NOASSERTION", "NONE"):
                lic = "UNKNOWN"
            purl = ""
            for ref in pkg.get("externalRefs") or []:
                if ref.get("referenceType") == "purl":
                    purl = ref.get("referenceLocator", "")
                    break
            items.append({
                "parent_name": parent_name,
                "parent_version": parent_version,
                "internal_type": "PEP 770 Embedded SBOM (SPDX)",
                "name": name,
                "version": ver or "unknown",
                "license": lic,
                "purl": purl or make_purl("generic", name, ver),
                "source": source_path,
                "component_type": "library",
            })

    return items


_VENDOR_DIR_ALIASES = {
    "setuptools": ("pkg_resources",),
}


def _find_vendored_license(dist: md.Distribution, pkg_name: str) -> str:
    """從 dist-info/licenses/.../_vendor/<pkg>/LICENSE* 或 _vendor/<pkg>*.dist-info/METADATA 推斷授權。"""
    norm = normalize_pkg_name(pkg_name)
    candidates = {norm, norm.replace("-", "_"), *_VENDOR_DIR_ALIASES.get(norm, ())}
    for f in dist.files or []:
        f_str = str(f).replace("\\", "/")
        low = f_str.lower()
        if "_vendor/" not in low:
            continue
        if any(f"/_vendor/{c}/" in low for c in candidates):
            if Path(low).name.startswith(("license", "copying")):
                try:
                    content = Path(dist.locate_file(f)).read_text(encoding="utf-8", errors="ignore")
                    inferred = _infer_license_from_body(content)
                    if inferred:
                        return inferred
                except OSError:
                    continue
        if any(f"/_vendor/{c}-" in low and low.endswith(".dist-info/metadata") for c in candidates):
            try:
                content = Path(dist.locate_file(f)).read_text(encoding="utf-8", errors="ignore")
                for line in content.splitlines():
                    if line.startswith("License-Expression:"):
                        val = line.split(":", 1)[1].strip()
                        if val:
                            return val
                    if line.startswith("License:"):
                        val = _normalize_license_text(line.split(":", 1)[1].strip())
                        if val:
                            return val
            except OSError:
                continue
    return "UNKNOWN"


def discover_internal_components(dist: md.Distribution) -> list[dict]:
    """掃描單一已安裝 Python 套件內部的 SBOM、vendored 套件與內嵌原生函式庫。
    若同一內部元件同時出現在 PEP 770 內嵌 SBOM 與 vendor.txt，會合併去重並補齊授權。"""
    parent_name = dist.metadata["Name"]
    parent_norm = normalize_pkg_name(parent_name)
    parent_ver = dist.version
    found: list[dict] = []
    by_key: dict[tuple[str, str], dict] = {}

    def add_or_merge(item: dict):
        item_norm = normalize_pkg_name(item["name"])
        # 略過內嵌 SBOM 中指向父工具本身的自參照項目（例如 pip -> pip==unknown）
        if item_norm == parent_norm and item["version"] in ("unknown", "", parent_ver):
            return
        key = (item_norm, item["version"])
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = item
            found.append(item)
            return
        # 合併 PEP 770 SBOM 與 vendor.txt 重複項目，保留較完整的授權與來源
        if item["internal_type"] not in existing["internal_type"]:
            if "PEP 770" in existing["internal_type"] and item["internal_type"] == "Vendored Library":
                existing["internal_type"] = "PEP 770 Embedded SBOM + Vendored"
            else:
                existing["internal_type"] = f"{existing['internal_type']} + {item['internal_type']}"
        if existing["license"] == "UNKNOWN" and item["license"] != "UNKNOWN":
            existing["license"] = item["license"]
        if item["source"] not in existing["source"]:
            existing["source"] = f"{existing['source']} ; {item['source']}"
        if existing["purl"].startswith("pkg:generic/") and item["purl"].startswith("pkg:pypi/"):
            existing["purl"] = item["purl"]

    files = list(dist.files or [])

    # 1. PEP 770 Embedded SBOM files (*.dist-info/sboms/*.json 或 Sbom-File metadata)
    sbom_candidates: list[str] = []
    for meta_sbom in dist.metadata.get_all("Sbom-File") or []:
        sbom_candidates.append(meta_sbom.strip())
    for f in files:
        f_str = str(f).replace("\\", "/")
        low = f_str.lower()
        if not low.endswith(".json"):
            continue
        if "/sboms/" in low or low.endswith((".cdx.json", ".spdx.json")) or "sbom" in Path(low).name:
            sbom_candidates.append(f_str)

    for cand in dict.fromkeys(sbom_candidates):
        try:
            p = Path(dist.locate_file(cand))
            if not p.exists():
                continue
            data = json.loads(p.read_text(encoding="utf-8"))
            for item in parse_embedded_sbom_json(data, f"{parent_name}:{cand}", parent_name, parent_ver):
                if item["license"] == "UNKNOWN":
                    item["license"] = _find_vendored_license(dist, item["name"])
                add_or_merge(item)
        except Exception:
            continue

    # 2. Vendored libraries (*vendor.txt，例如 pip/_vendor/vendor.txt)
    for f in files:
        f_str = str(f).replace("\\", "/")
        if Path(f_str).name.lower() == "vendor.txt":
            try:
                text = Path(dist.locate_file(f)).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for raw_line in text.splitlines():
                line = raw_line.split("#", 1)[0].strip()
                m = _PIN_RE.match(line)
                if not m:
                    continue
                v_name, v_ver = m.group(1), m.group(2)
                v_lic = _find_vendored_license(dist, v_name)
                add_or_merge({
                    "parent_name": parent_name,
                    "parent_version": parent_ver,
                    "internal_type": "Vendored Library",
                    "name": v_name,
                    "version": v_ver,
                    "license": v_lic,
                    "purl": make_purl("pypi", v_name, v_ver),
                    "source": f"{parent_name}:{f_str}",
                    "component_type": "library",
                })

    # 3. 已知編譯內嵌 C 函式庫（例如 lxml 內建的 libxml2 / libxslt）
    if parent_norm == "lxml":
        try:
            from lxml import etree

            libxml_ver = ".".join(str(x) for x in etree.LIBXML_VERSION)
            libxslt_ver = ".".join(str(x) for x in etree.LIBXSLT_VERSION)
            add_or_merge({
                "parent_name": parent_name,
                "parent_version": parent_ver,
                "internal_type": "Bundled C Library",
                "name": "libxml2",
                "version": libxml_ver,
                "license": "MIT",
                "purl": make_purl("generic", "libxml2", libxml_ver),
                "source": "lxml.etree.LIBXML_VERSION",
                "component_type": "library",
            })
            add_or_merge({
                "parent_name": parent_name,
                "parent_version": parent_ver,
                "internal_type": "Bundled C Library",
                "name": "libxslt",
                "version": libxslt_ver,
                "license": "MIT",
                "purl": make_purl("generic", "libxslt", libxslt_ver),
                "source": "lxml.etree.LIBXSLT_VERSION",
                "component_type": "library",
            })
        except Exception:
            pass

    # 4. Wheel 內附的原生共享庫（.libs/*.so* / *.dll / *.dylib，常見於 auditwheel/delvewheel）
    for f in files:
        f_str = str(f).replace("\\", "/")
        low = f_str.lower()
        if ".libs/" in low or low.endswith((".dll", ".dylib")) or ".so." in low:
            fname = Path(f_str).name
            m = _SHARED_LIB_NAME_RE.match(fname)
            lib_name = m.group(1) if m else fname
            add_or_merge({
                "parent_name": parent_name,
                "parent_version": parent_ver,
                "internal_type": "Bundled Native Shared Lib",
                "name": lib_name,
                "version": "bundled",
                "license": "See parent wheel licenses",
                "purl": make_purl("generic", lib_name, "bundled"),
                "source": f"{parent_name}:{f_str}",
                "component_type": "library",
            })

    return found


def discover_runtime_components() -> tuple[dict, list[dict]]:
    """偵測 Python 執行環境本身與其內嵌核心 C 函式庫（SQLite、OpenSSL、zlib、expat）。"""
    py_ver = platform.python_version()
    runtime = {
        "name": "Python",
        "version": py_ver,
        "category": "runtime-platform",
        "license": "PSF-2.0",
        "license_source": "runtime:stdlib",
        "purl": make_purl("generic", "python", py_ver),
        "homepage": "https://www.python.org/",
        "required_by": [PROJECT_NAME],
        "source": f"{platform.python_implementation()} ({platform.system()} {platform.machine()})",
    }

    openssl_raw = ssl.OPENSSL_VERSION
    openssl_m = re.search(r"(\d+\.\d+\.\d+[a-z0-9.-]*)", openssl_raw)
    openssl_ver = openssl_m.group(1) if openssl_m else openssl_raw

    expat_ver = pyexpat.EXPAT_VERSION.replace("expat_", "")

    embedded = [
        {
            "parent_name": "Python",
            "parent_version": py_ver,
            "internal_type": "Runtime Bundled C Library",
            "name": "sqlite",
            "version": sqlite3.sqlite_version,
            "license": "Public-Domain",
            "purl": make_purl("generic", "sqlite", sqlite3.sqlite_version),
            "source": "stdlib:sqlite3.sqlite_version",
            "component_type": "library",
        },
        {
            "parent_name": "Python",
            "parent_version": py_ver,
            "internal_type": "Runtime Bundled C Library",
            "name": "openssl",
            "version": openssl_ver,
            "license": "Apache-2.0",
            "purl": make_purl("generic", "openssl", openssl_ver),
            "source": f"stdlib:ssl.OPENSSL_VERSION ({openssl_raw})",
            "component_type": "library",
        },
        {
            "parent_name": "Python",
            "parent_version": py_ver,
            "internal_type": "Runtime Bundled C Library",
            "name": "zlib",
            "version": zlib.ZLIB_VERSION,
            "license": "Zlib",
            "purl": make_purl("generic", "zlib", zlib.ZLIB_VERSION),
            "source": "stdlib:zlib.ZLIB_VERSION",
            "component_type": "library",
        },
        {
            "parent_name": "Python",
            "parent_version": py_ver,
            "internal_type": "Runtime Bundled C Library",
            "name": "expat",
            "version": expat_ver,
            "license": "MIT",
            "purl": make_purl("generic", "expat", expat_ver),
            "source": f"stdlib:pyexpat.EXPAT_VERSION ({pyexpat.EXPAT_VERSION})",
            "component_type": "library",
        },
    ]
    return runtime, embedded


def detect_git_version(repo_root: Path) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo_root), "describe", "--tags", "--always"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "0.0.0"
    except Exception:
        return "0.0.0"


def collect_sbom_data(repo_root: Path, version: str | None = None, include_dev: bool = True) -> dict:
    """掃描整個環境與專案依賴，回傳結構化 SBOM 中介資料。"""
    app_version = version or detect_git_version(repo_root)
    runtime_direct = parse_requirements_file(repo_root / "requirements.txt")
    dev_direct = parse_requirements_file(repo_root / "requirements-dev.txt") if include_dev else {}

    installed: dict[str, md.Distribution] = {}
    for dist in md.distributions():
        name = dist.metadata.get("Name")
        if not name:
            continue
        norm = normalize_pkg_name(name)
        if norm not in installed:
            installed[norm] = dist

    # 建立套件間依賴邊
    adj: dict[str, list[tuple[str, str]]] = {}
    rev_deps: dict[str, list[str]] = {}
    edges: list[dict] = []

    for norm, dist in installed.items():
        deps = _parse_requires_dist(dist)
        adj[norm] = deps
        for dep_norm, spec in deps:
            if dep_norm in installed:
                rev_deps.setdefault(dep_norm, []).append(dist.metadata["Name"])
                edges.append({
                    "from_name": dist.metadata["Name"],
                    "from_version": dist.version,
                    "dep_type": "package-requires",
                    "to_name": installed[dep_norm].metadata["Name"],
                    "to_version": installed[dep_norm].version,
                    "specifier": spec,
                })

    # BFS 標記 runtime 與 dev 的傳遞依賴範圍
    def bfs(seeds: set[str]) -> set[str]:
        visited = set(s for s in seeds if s in installed)
        q = deque(visited)
        while q:
            cur = q.popleft()
            for dep_norm, _ in adj.get(cur, []):
                if dep_norm in installed and dep_norm not in visited:
                    visited.add(dep_norm)
                    q.append(dep_norm)
        return visited

    runtime_all = bfs(set(runtime_direct.keys()))
    dev_all = bfs(set(dev_direct.keys())) - runtime_all

    # 根專案對直接依賴的邊
    for norm, spec in sorted(runtime_direct.items()):
        if norm in installed:
            rev_deps.setdefault(norm, []).insert(0, f"{PROJECT_NAME} (requirements.txt)")
            edges.append({
                "from_name": PROJECT_NAME,
                "from_version": app_version,
                "dep_type": "runtime-direct",
                "to_name": installed[norm].metadata["Name"],
                "to_version": installed[norm].version,
                "specifier": spec,
            })
    for norm, spec in sorted(dev_direct.items()):
        if norm in installed and norm not in runtime_direct:
            rev_deps.setdefault(norm, []).insert(0, f"{PROJECT_NAME} (requirements-dev.txt)")
            edges.append({
                "from_name": PROJECT_NAME,
                "from_version": app_version,
                "dep_type": "dev-direct",
                "to_name": installed[norm].metadata["Name"],
                "to_version": installed[norm].version,
                "specifier": spec,
            })

    packages: list[dict] = []
    internal_components: list[dict] = []

    for norm in sorted(installed.keys()):
        dist = installed[norm]
        if norm in runtime_direct:
            cat = "runtime-direct"
        elif norm in runtime_all:
            cat = "runtime-transitive"
        elif norm in dev_direct:
            cat = "dev-direct"
        elif norm in dev_all:
            cat = "dev-transitive"
        else:
            if not include_dev:
                continue
            cat = "build-tool"

        lic, lic_src = extract_license(dist)
        internals = discover_internal_components(dist)
        internal_components.extend(internals)

        for ic in internals:
            edges.append({
                "from_name": dist.metadata["Name"],
                "from_version": dist.version,
                "dep_type": ic["internal_type"],
                "to_name": ic["name"],
                "to_version": ic["version"],
                "specifier": ic["source"],
            })

        packages.append({
            "name": dist.metadata["Name"],
            "norm_name": norm,
            "version": dist.version,
            "category": cat,
            "license": lic,
            "license_source": lic_src,
            "purl": make_purl("pypi", dist.metadata["Name"], dist.version),
            "homepage": extract_homepage(dist),
            "required_by": sorted(set(rev_deps.get(norm, []))),
            "source": f"site-packages ({dist.metadata['Name']}-{dist.version}.dist-info)",
            "internal_components": internals,
        })

    runtime_info, runtime_internals = discover_runtime_components()
    internal_components.extend(runtime_internals)
    for ic in runtime_internals:
        edges.append({
            "from_name": runtime_info["name"],
            "from_version": runtime_info["version"],
            "dep_type": ic["internal_type"],
            "to_name": ic["name"],
            "to_version": ic["version"],
            "specifier": ic["source"],
        })

    # 依重要度排序主套件清單
    cat_order = {
        "runtime-direct": 0,
        "runtime-transitive": 1,
        "dev-direct": 2,
        "dev-transitive": 3,
        "build-tool": 4,
    }
    packages.sort(key=lambda x: (cat_order.get(x["category"], 9), x["name"].lower()))
    internal_components.sort(key=lambda x: (x["parent_name"].lower(), x["internal_type"], x["name"].lower()))

    return {
        "project": PROJECT_NAME,
        "version": app_version,
        "project_url": PROJECT_URL,
        "project_license": PROJECT_LICENSE,
        "generated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "generated_at_tw": datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M:%S +08:00"),
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python_version": platform.python_version(),
        "runtime": runtime_info,
        "runtime_internals": runtime_internals,
        "packages": packages,
        "internal_components": internal_components,
        "edges": edges,
    }


def _cdx_license_obj(lic_str: str) -> list[dict]:
    if not lic_str or lic_str in ("UNKNOWN", "See parent wheel licenses"):
        return []
    if " OR " in lic_str or " AND " in lic_str:
        return [{"expression": lic_str}]
    if "/" in lic_str:
        return [{"license": {"name": lic_str}}]
    return [{"license": {"id": lic_str}}]


def build_cyclonedx(sbom_data: dict) -> dict:
    """產出標準 CycloneDX 1.5 JSON，包含巢狀內部 SBOM／vendored／C 函式庫與依賴圖。"""
    root_ref = f"pkg:github/ohpargsohp/{sbom_data['project']}@{sbom_data['version']}"
    components: list[dict] = []
    dep_map: dict[str, set[str]] = {root_ref: set()}

    # 1. Python Runtime + 內嵌 C 函式庫
    rt = sbom_data["runtime"]
    rt_ref = rt["purl"]
    rt_sub_comps = []
    dep_map[rt_ref] = set()
    for ic in sbom_data["runtime_internals"]:
        sub_ref = f"{ic['purl']}?parent=python"
        rt_sub_comps.append({
            "type": ic["component_type"],
            "bom-ref": sub_ref,
            "name": ic["name"],
            "version": ic["version"],
            "purl": ic["purl"],
            "licenses": _cdx_license_obj(ic["license"]),
            "properties": [
                {"name": "tsf:internal-type", "value": ic["internal_type"]},
                {"name": "tsf:discovery-source", "value": ic["source"]},
            ],
        })
        dep_map[rt_ref].add(sub_ref)

    components.append({
        "type": "platform",
        "bom-ref": rt_ref,
        "name": rt["name"],
        "version": rt["version"],
        "purl": rt["purl"],
        "licenses": _cdx_license_obj(rt["license"]),
        "externalReferences": [{"type": "website", "url": rt["homepage"]}],
        "properties": [
            {"name": "tsf:category", "value": rt["category"]},
            {"name": "tsf:discovery-source", "value": rt["source"]},
        ],
        "components": rt_sub_comps,
    })
    dep_map[root_ref].add(rt_ref)

    # 2. 所有 Python 套件（含各自內部 SBOM／vendored／C 函式庫）
    purl_by_name = {p["name"]: p["purl"] for p in sbom_data["packages"]}

    for p in sbom_data["packages"]:
        p_ref = p["purl"]
        dep_map.setdefault(p_ref, set())
        if p["category"] in ("runtime-direct", "dev-direct"):
            dep_map[root_ref].add(p_ref)

        sub_comps = []
        for ic in p["internal_components"]:
            sub_ref = f"{ic['purl']}?parent={p['norm_name']}"
            sub_comps.append({
                "type": ic["component_type"],
                "bom-ref": sub_ref,
                "name": ic["name"],
                "version": ic["version"],
                "purl": ic["purl"],
                "licenses": _cdx_license_obj(ic["license"]),
                "properties": [
                    {"name": "tsf:internal-type", "value": ic["internal_type"]},
                    {"name": "tsf:discovery-source", "value": ic["source"]},
                ],
            })
            dep_map[p_ref].add(sub_ref)

        comp: dict = {
            "type": "library",
            "bom-ref": p_ref,
            "name": p["name"],
            "version": p["version"],
            "purl": p["purl"],
            "scope": "required" if p["category"].startswith("runtime") else "optional",
            "licenses": _cdx_license_obj(p["license"]),
            "properties": [
                {"name": "tsf:category", "value": p["category"]},
                {"name": "tsf:license-source", "value": p["license_source"]},
                {"name": "tsf:internal-component-count", "value": str(len(sub_comps))},
            ],
        }
        if p["homepage"]:
            comp["externalReferences"] = [{"type": "website", "url": p["homepage"]}]
        if sub_comps:
            comp["components"] = sub_comps
        components.append(comp)

    # 補入套件之間的依賴邊
    for edge in sbom_data["edges"]:
        if edge["dep_type"] == "package-requires":
            src_ref = purl_by_name.get(edge["from_name"])
            dst_ref = purl_by_name.get(edge["to_name"])
            if src_ref and dst_ref:
                dep_map.setdefault(src_ref, set()).add(dst_ref)

    dependencies = [
        {"ref": ref, "dependsOn": sorted(targets)}
        for ref, targets in sorted(dep_map.items())
    ]

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": sbom_data["generated_at_utc"],
            "tools": [
                {
                    "vendor": "taiwan-stock-flow",
                    "name": "sbom.py",
                    "version": sbom_data["version"],
                }
            ],
            "component": {
                "type": "application",
                "bom-ref": root_ref,
                "name": sbom_data["project"],
                "version": sbom_data["version"],
                "purl": root_ref,
                "licenses": [{"license": {"id": sbom_data["project_license"]}}],
                "externalReferences": [{"type": "vcs", "url": sbom_data["project_url"]}],
            },
        },
        "components": components,
        "dependencies": dependencies,
    }


def export_sbom_excel(sbom_data: dict, out_path: Path) -> Path:
    """產出給人看與安全合規稽核用的專業多頁籤 SBOM Excel 報表。"""
    wb = Workbook()

    # 樣式定義
    header_fill = PatternFill("solid", fgColor="1E293B")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    section_fill = PatternFill("solid", fgColor="E2E8F0")
    section_font = Font(name="Calibri", size=11, bold=True, color="0F172A")
    title_font = Font(name="Calibri", size=15, bold=True, color="0F172A")
    body_font = Font(name="Calibri", size=10.5, color="1E293B")
    bold_font = Font(name="Calibri", size=10.5, bold=True, color="0F172A")
    zebra_fill = PatternFill("solid", fgColor="F8FAFC")
    thin_side = Side(style="thin", color="CBD5E1")
    grid_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    cat_fills = {
        "runtime-direct": PatternFill("solid", fgColor="DBEAFE"),
        "runtime-transitive": PatternFill("solid", fgColor="E0F2FE"),
        "dev-direct": PatternFill("solid", fgColor="EDE9FE"),
        "dev-transitive": PatternFill("solid", fgColor="F3E8FF"),
        "build-tool": PatternFill("solid", fgColor="FEF3C7"),
        "runtime-platform": PatternFill("solid", fgColor="DCFCE7"),
        "internal-sbom": PatternFill("solid", fgColor="CCFBF1"),
    }
    warn_fill = PatternFill("solid", fgColor="FEE2E2")
    ok_fill = PatternFill("solid", fgColor="DCFCE7")

    def style_header_row(ws, row_idx: int, col_count: int):
        ws.row_dimensions[row_idx].height = 24
        for col in range(1, col_count + 1):
            c = ws.cell(row_idx, col)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            c.border = grid_border

    def autofit(ws, max_width=52):
        for col_cells in ws.columns:
            col_letter = get_column_letter(col_cells[0].column)
            best = 10
            for cell in col_cells:
                val = "" if cell.value is None else str(cell.value)
                # 中文約佔 1.7 倍寬度
                w = sum(1.7 if ord(ch) > 127 else 1.0 for ch in val)
                if w > best:
                    best = w
            ws.column_dimensions[col_letter].width = min(best + 3, max_width)

    # 計算總覽統計
    all_rows_flat: list[dict] = []
    rt = sbom_data["runtime"]
    all_rows_flat.append({
        "layer": "L0 執行平台",
        "category": rt["category"],
        "parent": sbom_data["project"],
        "name": rt["name"],
        "version": rt["version"],
        "license": rt["license"],
        "purl": rt["purl"],
        "source": rt["source"],
        "required_by": ", ".join(rt["required_by"]),
        "homepage": rt["homepage"],
    })
    for p in sbom_data["packages"]:
        layer = "L1 直接依賴" if p["category"].endswith("direct") else (
            "L2 遞移依賴" if p["category"].endswith("transitive") else "L2 建置工具"
        )
        all_rows_flat.append({
            "layer": layer,
            "category": p["category"],
            "parent": sbom_data["project"],
            "name": p["name"],
            "version": p["version"],
            "license": p["license"],
            "purl": p["purl"],
            "source": p["source"],
            "required_by": ", ".join(p["required_by"]),
            "homepage": p["homepage"],
        })
    for ic in sbom_data["internal_components"]:
        all_rows_flat.append({
            "layer": "L3 工具內部/內嵌",
            "category": ic["internal_type"],
            "parent": f"{ic['parent_name']}=={ic['parent_version']}",
            "name": ic["name"],
            "version": ic["version"],
            "license": ic["license"],
            "purl": ic["purl"],
            "source": ic["source"],
            "required_by": ic["parent_name"],
            "homepage": "",
        })

    cat_counts = Counter(p["category"] for p in sbom_data["packages"])
    internal_counts = Counter(ic["internal_type"] for ic in sbom_data["internal_components"])
    license_counts = Counter(r["license"] for r in all_rows_flat)
    copyleft_hits = [
        r for r in all_rows_flat
        if any(k in r["license"].lower() for k in _COPYLEFT_KEYWORDS)
    ]

    # ========== Sheet 1: 總覽 ==========
    ws_sum = wb.active
    ws_sum.title = "總覽"
    ws_sum.views.sheetView[0].showGridLines = True

    ws_sum["A1"] = f"{sbom_data['project']} — Software Bill of Materials (SBOM)"
    ws_sum["A1"].font = title_font
    ws_sum.merge_cells("A1:D1")
    ws_sum.row_dimensions[1].height = 28

    meta_rows = [
        ("專案名稱", sbom_data["project"], "專案版本", sbom_data["version"]),
        ("專案授權", sbom_data["project_license"], "掃描時間 (台灣時間)", sbom_data["generated_at_tw"]),
        ("Python 執行環境", f"Python {sbom_data['python_version']}", "掃描主機平台", sbom_data["platform"]),
        ("專案網址", sbom_data["project_url"], "標準格式", "CycloneDX 1.5 JSON + Excel"),
        (
            "元件總數（含內部嵌套）",
            len(all_rows_flat),
            "Copyleft (GPL/LGPL/AGPL) 檢查",
            f"⚠️ 檢出 {len(copyleft_hits)} 項" if copyleft_hits else "✅ 無 GPL/AGPL/LGPL 傳染性授權",
        ),
    ]
    for idx, (k1, v1, k2, v2) in enumerate(meta_rows, start=3):
        ws_sum.cell(idx, 1, k1).font = bold_font
        ws_sum.cell(idx, 2, v1).font = body_font
        ws_sum.cell(idx, 3, k2).font = bold_font
        c4 = ws_sum.cell(idx, 4, v2)
        c4.font = bold_font if idx == 7 else body_font
        if idx == 7:
            c4.fill = warn_fill if copyleft_hits else ok_fill
        for col in range(1, 5):
            ws_sum.cell(idx, col).border = grid_border
            if col in (1, 3):
                ws_sum.cell(idx, col).fill = zebra_fill

    # 元件分類統計表
    row_cursor = 9
    ws_sum.cell(row_cursor, 1, "一、元件層級與分類統計").font = section_font
    ws_sum.merge_cells(start_row=row_cursor, start_column=1, end_row=row_cursor, end_column=4)
    ws_sum.cell(row_cursor, 1).fill = section_fill
    row_cursor += 1

    ws_sum.append(["分類代碼", "中文說明", "數量", "備註"])
    style_header_row(ws_sum, row_cursor, 4)
    row_cursor += 1

    summary_breakdown = [
        ("runtime-direct", "執行期直接依賴 (requirements.txt)", cat_counts.get("runtime-direct", 0), "程式運行必裝"),
        ("runtime-transitive", "執行期遞移依賴", cat_counts.get("runtime-transitive", 0), "由直接依賴拉入"),
        ("dev-direct", "開發／測試直接依賴 (requirements-dev.txt)", cat_counts.get("dev-direct", 0), "僅開發測試與 CI"),
        ("dev-transitive", "開發／測試遞移依賴", cat_counts.get("dev-transitive", 0), "由 pytest 等拉入"),
        ("build-tool", "建置／安裝工具 (pip 等)", cat_counts.get("build-tool", 0), "環境工具本身"),
        ("runtime-platform", "Python 執行平台", 1, f"Python {sbom_data['python_version']}"),
    ]
    for itype, cnt in sorted(internal_counts.items()):
        summary_breakdown.append((itype, "工具內部／內嵌次級元件（詳見「內部與嵌套SBOM」頁籤）", cnt, "內部 SBOM / Vendored / C 函式庫"))

    for cat_code, desc, cnt, note in summary_breakdown:
        ws_sum.append([cat_code, desc, cnt, note])
        for col in range(1, 5):
            cell = ws_sum.cell(row_cursor, col)
            cell.font = body_font
            cell.border = grid_border
        ws_sum.cell(row_cursor, 1).fill = cat_fills.get(cat_code, cat_fills["internal-sbom"])
        row_cursor += 1

    # 授權分布表
    row_cursor += 1
    ws_sum.cell(row_cursor, 1, "二、開源授權分布（含內部嵌套元件）").font = section_font
    ws_sum.merge_cells(start_row=row_cursor, start_column=1, end_row=row_cursor, end_column=4)
    ws_sum.cell(row_cursor, 1).fill = section_fill
    row_cursor += 1

    ws_sum.append(["授權類型 (License)", "元件數量", "佔比", "合規分類"])
    style_header_row(ws_sum, row_cursor, 4)
    row_cursor += 1

    total_n = max(len(all_rows_flat), 1)
    for lic, cnt in license_counts.most_common():
        low = lic.lower()
        if any(k in low for k in _COPYLEFT_KEYWORDS):
            risk = "⚠️ Copyleft（需檢視）"
        elif "mpl" in low:
            risk = "弱 Copyleft（檔案級）"
        elif lic in ("UNKNOWN", "See parent wheel licenses"):
            risk = "待人工確認"
        else:
            risk = "寬鬆授權（Permissive）"
        ws_sum.append([lic, cnt, f"{cnt / total_n * 100:.1f}%", risk])
        for col in range(1, 5):
            c = ws_sum.cell(row_cursor, col)
            c.font = body_font
            c.border = grid_border
        row_cursor += 1

    autofit(ws_sum)

    # ========== Sheet 2: 全部元件清單 ==========
    ws_all = wb.create_sheet("全部元件清單")
    all_headers = [
        "層級", "分類", "所屬父元件", "元件名稱", "版本",
        "授權 (License)", "PURL 識別碼", "來源依據", "被誰依賴", "專案網址",
    ]
    ws_all.append(all_headers)
    style_header_row(ws_all, 1, len(all_headers))
    ws_all.freeze_panes = "A2"

    for idx, r in enumerate(all_rows_flat, start=2):
        ws_all.append([
            r["layer"], r["category"], r["parent"], r["name"], r["version"],
            r["license"], r["purl"], r["source"], r["required_by"], r["homepage"],
        ])
        for col in range(1, len(all_headers) + 1):
            c = ws_all.cell(idx, col)
            c.font = body_font
            c.border = grid_border
            if idx % 2 == 1:
                c.fill = zebra_fill
        ws_all.cell(idx, 2).fill = cat_fills.get(r["category"], cat_fills["internal-sbom"])

    ws_all.auto_filter.ref = f"A1:{get_column_letter(len(all_headers))}{len(all_rows_flat) + 1}"
    autofit(ws_all)

    # ========== Sheet 3: 內部與嵌套 SBOM ==========
    ws_int = wb.create_sheet("內部與嵌套SBOM")
    int_headers = [
        "所屬工具／套件", "父元件版本", "內部元件類型", "內部元件名稱",
        "版本", "授權 (License)", "PURL 識別碼", "原始內部 SBOM／偵測來源",
    ]
    ws_int.append(int_headers)
    style_header_row(ws_int, 1, len(int_headers))
    ws_int.freeze_panes = "A2"

    for idx, ic in enumerate(sbom_data["internal_components"], start=2):
        ws_int.append([
            ic["parent_name"], ic["parent_version"], ic["internal_type"], ic["name"],
            ic["version"], ic["license"], ic["purl"], ic["source"],
        ])
        for col in range(1, len(int_headers) + 1):
            c = ws_int.cell(idx, col)
            c.font = body_font
            c.border = grid_border
            if idx % 2 == 1:
                c.fill = zebra_fill
        ws_int.cell(idx, 3).fill = cat_fills["internal-sbom"]

    ws_int.auto_filter.ref = f"A1:{get_column_letter(len(int_headers))}{max(len(sbom_data['internal_components']) + 1, 2)}"
    autofit(ws_int)

    # ========== Sheet 4: 依賴關係樹 ==========
    ws_dep = wb.create_sheet("依賴關係樹")
    dep_headers = ["來源元件", "來源版本", "依賴類型", "目標元件", "目標版本", "版本需求／來源"]
    ws_dep.append(dep_headers)
    style_header_row(ws_dep, 1, len(dep_headers))
    ws_dep.freeze_panes = "A2"

    for idx, e in enumerate(sbom_data["edges"], start=2):
        ws_dep.append([
            e["from_name"], e["from_version"], e["dep_type"],
            e["to_name"], e["to_version"], e["specifier"],
        ])
        for col in range(1, len(dep_headers) + 1):
            c = ws_dep.cell(idx, col)
            c.font = body_font
            c.border = grid_border
            if idx % 2 == 1:
                c.fill = zebra_fill

    ws_dep.auto_filter.ref = f"A1:{get_column_letter(len(dep_headers))}{max(len(sbom_data['edges']) + 1, 2)}"
    autofit(ws_dep)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path


def build_markdown_summary(sbom_data: dict, json_filename: str, xlsx_filename: str) -> str:
    cat_counts = Counter(p["category"] for p in sbom_data["packages"])
    int_counts = Counter(ic["internal_type"] for ic in sbom_data["internal_components"])
    total_all = 1 + len(sbom_data["packages"]) + len(sbom_data["internal_components"])

    lines = [
        "### SBOM (Software Bill of Materials)",
        "",
        f"Generated automatically by `sbom.py` on Python `{sbom_data['python_version']}` ({sbom_data['platform']}).",
        "",
        f"- **CycloneDX 1.5 JSON**: `{json_filename}` (machine-readable, includes nested internal SBOMs & dependency graph)",
        f"- **Human-readable Excel**: `{xlsx_filename}` (4 sheets: 總覽, 全部元件清單, 內部與嵌套SBOM, 依賴關係樹)",
        "",
        "| Category | Count |",
        "| --- | ---: |",
        f"| Runtime direct (`requirements.txt`) | {cat_counts.get('runtime-direct', 0)} |",
        f"| Runtime transitive | {cat_counts.get('runtime-transitive', 0)} |",
        f"| Dev/Test (`requirements-dev.txt` + transitive) | {cat_counts.get('dev-direct', 0) + cat_counts.get('dev-transitive', 0)} |",
        f"| Build tools (`pip`, etc.) | {cat_counts.get('build-tool', 0)} |",
        f"| Python runtime platform | 1 |",
    ]
    for itype, cnt in sorted(int_counts.items()):
        lines.append(f"| Internal / Embedded — {itype} | {cnt} |")
    lines.append(f"| **Total tracked components** | **{total_all}** |")
    return "\n".join(lines) + "\n"


def generate_sbom(
    repo_root: Path | str = ".",
    out_dir: Path | str = "dist",
    version: str | None = None,
    prefix: str | None = None,
    include_dev: bool = True,
) -> dict[str, Path]:
    repo_path = Path(repo_root).resolve()
    out_path = Path(out_dir)
    if not out_path.is_absolute():
        out_path = repo_path / out_path
    out_path.mkdir(parents=True, exist_ok=True)

    sbom_data = collect_sbom_data(repo_path, version=version, include_dev=include_dev)
    base = prefix or f"{sbom_data['project']}-{sbom_data['version']}"

    json_file = out_path / f"{base}-sbom.cdx.json"
    xlsx_file = out_path / f"{base}-sbom.xlsx"
    md_file = out_path / f"{base}-sbom-summary.md"

    cdx = build_cyclonedx(sbom_data)
    json_file.write_text(json.dumps(cdx, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    export_sbom_excel(sbom_data, xlsx_file)
    md_file.write_text(
        build_markdown_summary(sbom_data, json_file.name, xlsx_file.name),
        encoding="utf-8",
    )
    return {"json": json_file, "xlsx": xlsx_file, "summary": md_file, "data": sbom_data}


def main():
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Generate CycloneDX JSON and human-readable Excel SBOM.")
    parser.add_argument("--out-dir", default="dist", help="Output directory (default: dist)")
    parser.add_argument("--version", default=None, help="Release version label (default: git describe)")
    parser.add_argument("--prefix", default=None, help="Filename prefix (default: taiwan-stock-flow-<version>)")
    parser.add_argument("--runtime-only", action="store_true", help="Exclude dev/test and build tools")
    args = parser.parse_args()

    res = generate_sbom(
        repo_root=Path(__file__).resolve().parent,
        out_dir=args.out_dir,
        version=args.version,
        prefix=args.prefix,
        include_dev=not args.runtime_only,
    )
    data = res["data"]
    print(f"✅ SBOM 產出完成（版本：{data['version']}）")
    print(f"   📦 Python 套件：{len(data['packages'])} 個｜工具內部／內嵌元件：{len(data['internal_components'])} 個")
    print(f"   🧾 CycloneDX JSON：{res['json']}")
    print(f"   📊 Excel 報表    ：{res['xlsx']}")
    print(f"   📝 Markdown 摘要 ：{res['summary']}")


if __name__ == "__main__":
    main()
