import json
from pathlib import Path
from types import SimpleNamespace

from openpyxl import load_workbook

import sbom


def test_parse_embedded_cyclonedx_and_spdx_sboms():
    cdx_embedded = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "components": [
            {
                "type": "library",
                "name": "libfoo",
                "version": "1.2.3",
                "purl": "pkg:generic/libfoo@1.2.3",
                "licenses": [{"license": {"id": "MIT"}}],
                "components": [
                    {
                        "type": "library",
                        "name": "libbar",
                        "version": "0.9.0",
                        "licenses": [{"expression": "Apache-2.0 OR MIT"}],
                    }
                ],
            }
        ],
    }
    res_cdx = sbom.parse_embedded_sbom_json(
        cdx_embedded, "demo:demo.dist-info/sboms/auditwheel.cdx.json", "demo", "1.0.0"
    )
    assert len(res_cdx) == 2
    assert res_cdx[0]["name"] == "libfoo"
    assert res_cdx[0]["internal_type"] == "PEP 770 Embedded SBOM (CycloneDX)"
    assert res_cdx[1]["name"] == "libbar"
    assert res_cdx[1]["license"] == "Apache-2.0 OR MIT"

    spdx_embedded = {
        "spdxVersion": "SPDX-2.3",
        "packages": [
            {
                "name": "libbaz",
                "versionInfo": "2.0.1",
                "licenseConcluded": "BSD-3-Clause",
                "externalRefs": [
                    {"referenceType": "purl", "referenceLocator": "pkg:generic/libbaz@2.0.1"}
                ],
            }
        ],
    }
    res_spdx = sbom.parse_embedded_sbom_json(
        spdx_embedded, "demo:demo.dist-info/sboms/pkg.spdx.json", "demo", "1.0.0"
    )
    assert len(res_spdx) == 1
    assert res_spdx[0]["name"] == "libbaz"
    assert res_spdx[0]["license"] == "BSD-3-Clause"
    assert res_spdx[0]["purl"] == "pkg:generic/libbaz@2.0.1"


def test_discover_internal_components_merges_pep770_and_vendor_txt(tmp_path):
    sbom_file = tmp_path / "demo-1.0.dist-info" / "sboms" / "bundled.cdx.json"
    sbom_file.parent.mkdir(parents=True)
    sbom_file.write_text(
        json.dumps({
            "bomFormat": "CycloneDX",
            "specVersion": "1.5",
            "components": [
                {"name": "demo", "version": ""},  # 自參照應被略過
                {"name": "inner-c-lib", "version": "3.4.5", "licenses": [{"license": {"id": "MIT"}}]},
                {"name": "vendored-pkg", "version": "1.2.3"},  # 與 vendor.txt 重疊且未填 license
            ],
        }),
        encoding="utf-8",
    )
    vendor_file = tmp_path / "demo" / "_vendor" / "vendor.txt"
    vendor_file.parent.mkdir(parents=True)
    vendor_file.write_text("vendored-pkg==1.2.3\n  sub-pkg==4.5.6 # comment\n", encoding="utf-8")

    lic_file = tmp_path / "demo-1.0.dist-info" / "licenses" / "_vendor" / "vendored_pkg" / "LICENSE"
    lic_file.parent.mkdir(parents=True)
    lic_file.write_text("MIT License\nPermission is hereby granted, free of charge...", encoding="utf-8")

    isc_file = tmp_path / "demo-1.0.dist-info" / "licenses" / "_vendor" / "sub_pkg" / "LICENSE"
    isc_file.parent.mkdir(parents=True)
    isc_file.write_text(
        "Permission to use, copy, modify, and distribute this software for any purpose with or without fee is hereby granted.",
        encoding="utf-8",
    )

    rel_files = [
        "demo-1.0.dist-info/sboms/bundled.cdx.json",
        "demo/_vendor/vendor.txt",
        "demo-1.0.dist-info/licenses/_vendor/vendored_pkg/LICENSE",
        "demo-1.0.dist-info/licenses/_vendor/sub_pkg/LICENSE",
    ]

    class FakeMeta:
        def __getitem__(self, k):
            return {"Name": "demo"}[k]

        def get_all(self, k):
            return []

    fake_dist = SimpleNamespace(
        metadata=FakeMeta(),
        version="1.0.0",
        files=rel_files,
        locate_file=lambda f: tmp_path / f,
    )

    items = sbom.discover_internal_components(fake_dist)
    by_name = {i["name"]: i for i in items}
    assert "demo" not in by_name
    assert len(items) == 3  # vendored-pkg 合併去重為 1 筆
    assert by_name["inner-c-lib"]["internal_type"] == "PEP 770 Embedded SBOM (CycloneDX)"
    assert by_name["vendored-pkg"]["internal_type"] == "PEP 770 Embedded SBOM + Vendored"
    assert by_name["vendored-pkg"]["license"] == "MIT"
    assert by_name["sub-pkg"]["license"] == "ISC"


def test_generate_sbom_outputs_valid_cyclonedx_and_excel(tmp_path):
    repo_root = Path(__file__).resolve().parent.parent
    res = sbom.generate_sbom(repo_root=repo_root, out_dir=tmp_path, version="v1.4.0-test")

    # 確認執行期套件與核心內部元件（Python / lxml / pip）無 UNKNOWN 授權殘留
    runtime_unknowns = [
        c["name"]
        for c in res["data"]["packages"]
        if c["category"].startswith("runtime") and c["license"] == "UNKNOWN"
    ]
    assert runtime_unknowns == [], f"Unexpected UNKNOWN runtime licenses: {runtime_unknowns}"
    core_internal_unknowns = [
        f"{c['parent_name']}->{c['name']}"
        for c in res["data"]["internal_components"]
        if c["parent_name"].lower() in ("python", "lxml", "pip") and c["license"] == "UNKNOWN"
    ]
    assert core_internal_unknowns == [], f"Unexpected UNKNOWN internal licenses: {core_internal_unknowns}"

    cdx = json.loads(res["json"].read_text(encoding="utf-8"))
    assert cdx["bomFormat"] == "CycloneDX"
    assert cdx["specVersion"] == "1.5"
    assert cdx["metadata"]["component"]["name"] == "taiwan-stock-flow"
    assert cdx["metadata"]["component"]["version"] == "v1.4.0-test"

    comp_by_name = {c["name"]: c for c in cdx["components"]}
    assert "requests" in comp_by_name
    assert "openpyxl" in comp_by_name
    assert "lxml" in comp_by_name
    # lxml 應含內部 C 函式庫 libxml2 / libxslt
    lxml_nested = {c["name"] for c in comp_by_name["lxml"].get("components", [])}
    assert {"libxml2", "libxslt"}.issubset(lxml_nested)
    # Python runtime 應含內嵌 sqlite / openssl
    py_nested = {c["name"] for c in comp_by_name["Python"].get("components", [])}
    assert {"sqlite", "openssl"}.issubset(py_nested)

    wb = load_workbook(res["xlsx"])
    assert wb.sheetnames == ["總覽", "全部元件清單", "內部與嵌套SBOM", "依賴關係樹"]
    assert wb["全部元件清單"].max_row > 20
    assert wb["內部與嵌套SBOM"].max_row > 5
    assert wb["依賴關係樹"].max_row > 10
