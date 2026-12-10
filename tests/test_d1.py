"""Focused tests for the isolated D1 capability-snapshot experiment."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from contextweaver.d1 import (
    _validate_snapshot,
    build_snapshot,
    diff_snapshots,
    load_snapshot,
    main,
)


def _write_mcp(
    path: Path,
    *,
    description: str = "Search invoices",
    required: bool = False,
) -> None:
    schema = {
        "type": "object",
        "properties": {"query": {"type": "string"}},
    }
    if required:
        schema["required"] = ["query"]
    path.write_text(
        json.dumps(
            {
                "_source": "example-server",
                "tools": [
                    {
                        "name": "billing.search_invoices",
                        "description": description,
                        "inputSchema": schema,
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _write_openapi(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "openapi": "3.1.0",
                "info": {"title": "Example", "version": "1"},
                "paths": {
                    "/invoices": {
                        "get": {
                            "operationId": "listInvoices",
                            "summary": "List invoices",
                            "responses": {"200": {"description": "OK"}},
                        }
                    }
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def test_snapshot_is_path_independent_and_deterministic(tmp_path: Path) -> None:
    first = tmp_path / "a.json"
    second = tmp_path / "elsewhere.json"
    _write_mcp(first)
    second.write_bytes(first.read_bytes())

    one = build_snapshot(first, "mcp")
    two = build_snapshot(second, "mcp")

    assert one == two
    assert one["capabilities"][0]["id"] == "mcp:billing.search_invoices"
    assert one["capability_digest"].startswith("sha256:")
    assert not _validate_snapshot(one)


def test_mcp_schema_change_is_one_contract_change_not_remove_add(tmp_path: Path) -> None:
    before_path = tmp_path / "before.json"
    after_path = tmp_path / "after.json"
    _write_mcp(before_path, required=False)
    _write_mcp(after_path, required=True)

    report = diff_snapshots(
        build_snapshot(before_path, "mcp"),
        build_snapshot(after_path, "mcp"),
    )

    assert report["added"] == []
    assert report["removed"] == []
    assert report["has_changes"] is True
    assert report["changed"] == [
        {
            "id": "mcp:billing.search_invoices",
            "classification": "contract_changed",
            "risk": "potentially_breaking",
            "paths": ["/args_schema/required", "/normalized_id"],
        }
    ]


def test_description_only_change_is_separated_from_contract_change(tmp_path: Path) -> None:
    before_path = tmp_path / "before.json"
    after_path = tmp_path / "after.json"
    _write_mcp(before_path, description="Search invoices")
    _write_mcp(after_path, description="Search invoices by customer or date")

    report = diff_snapshots(
        build_snapshot(before_path, "mcp"),
        build_snapshot(after_path, "mcp"),
    )

    assert report["changed"] == [
        {
            "id": "mcp:billing.search_invoices",
            "classification": "documentation_only",
            "risk": "none",
            "paths": ["/description"],
        }
    ]


def test_openapi_source_normalizes_without_network(tmp_path: Path) -> None:
    source = tmp_path / "openapi.json"
    _write_openapi(source)

    snapshot = build_snapshot(source, "openapi")

    assert snapshot["source"]["type"] == "openapi"
    assert [item["id"] for item in snapshot["capabilities"]] == ["openapi:listInvoices"]
    assert not _validate_snapshot(snapshot)


def test_verify_rejects_tampered_capability_payload(tmp_path: Path) -> None:
    source = tmp_path / "mcp.json"
    snapshot_path = tmp_path / "snapshot.json"
    _write_mcp(source)
    snapshot = build_snapshot(source, "mcp")
    snapshot["capabilities"][0]["description"] = "tampered"
    snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")

    assert "capability_digest does not match capabilities" in _validate_snapshot(snapshot)
    assert main(["verify", str(snapshot_path)]) == 1


def test_diff_check_exit_code_is_opt_in(tmp_path: Path) -> None:
    before_source = tmp_path / "before-source.json"
    after_source = tmp_path / "after-source.json"
    before_snapshot = tmp_path / "before-snapshot.json"
    after_snapshot = tmp_path / "after-snapshot.json"
    _write_mcp(before_source)
    _write_mcp(after_source, description="Changed")
    before_snapshot.write_text(json.dumps(build_snapshot(before_source, "mcp")), encoding="utf-8")
    after_snapshot.write_text(json.dumps(build_snapshot(after_source, "mcp")), encoding="utf-8")

    assert load_snapshot(before_snapshot)["schema"].endswith("@1")
    assert main(["diff", str(before_snapshot), str(after_snapshot)]) == 0
    assert main(["diff", str(before_snapshot), str(after_snapshot), "--check"]) == 1


@pytest.mark.parametrize(
    "edit",
    [
        "response",
        "security",
        "location",
        "override",
        "body_required",
        "constraint",
        "media",
        "ref_sibling",
        "recursive_ref",
        "input_type",
        "format",
        "legacy",
    ],
)
def test_openapi_review(tmp_path: Path, capsys: pytest.CaptureFixture[str], edit: str) -> None:
    path = tmp_path / "api.json"
    _write_openapi(path)
    doc = json.loads(path.read_text())
    item = doc["paths"]["/invoices"]
    op = item["get"]
    param = {"name": "q", "in": "query", "schema": {"type": "string"}}
    op["parameters"] = [param]
    body = {"type": "object", "properties": {"x": {"type": "string"}}}
    content = {"application/json": {"schema": body}}
    op["requestBody"] = {"content": content}
    response = {"type": "string"}
    op["responses"]["200"]["content"] = {"application/json": {"schema": response}}
    doc["components"] = {"securitySchemes": {"auth": {"type": "http", "scheme": "bearer"}}}
    doc["security"] = [{"auth": []}]
    if edit == "location":
        op["parameters"].append(dict(param, **{"in": "header"}))
    if edit == "override":
        item["parameters"] = [dict(param, required=True)]
    if edit in {"ref_sibling", "recursive_ref"}:
        ref = {"$ref": "#/components/schemas/Node"}
        node = {"type": "object", "properties": {"next": dict(ref)}}
        doc["components"]["schemas"] = {"Node": node}
        param["schema"] = ref

    before, after = tmp_path / "before", tmp_path / "after"

    def snapshot(dest: Path) -> None:
        assert main(["snapshot", str(path), "--source-type", "openapi", "-o", str(dest)]) == 0

    path.write_text(json.dumps(doc))
    snapshot(before)
    if edit in {"response", "legacy"}:
        response["type"] = "integer"
    elif edit == "security":
        doc["security"] = []
    elif edit == "location":
        param["schema"] = {"type": "integer"}
    elif edit == "override":
        param["required"] = True
    elif edit == "body_required":
        op["requestBody"]["required"] = True
    elif edit == "constraint":
        body["additionalProperties"] = False
    elif edit == "media":
        content["text/plain"] = {"schema": {"type": "string"}}
    elif edit == "ref_sibling":
        ref["description"] = "Sibling"
    elif edit == "recursive_ref":
        node["properties"]["next"]["description"] = "Recursive edge"
    elif edit == "input_type":
        param["schema"]["type"] = "integer"
    path.write_text(json.dumps(doc, sort_keys=True, indent=2))
    snapshot(after)
    if edit == "legacy":
        old = json.loads(before.read_text())
        del old["source"]["document_digest"]
        before.write_text(json.dumps(old))
    status = main(["diff", str(before), str(after), "--check"])
    report = json.loads(capsys.readouterr().out)
    assert report["source_changed"]
    assert status == int(edit != "format")
    assert report["added"] == report["removed"] == []
    assert report["has_changes"] == bool(report["changed"]) == (edit == "input_type")
    if edit == "format":
        assert report["disposition"] == "clean"
    elif edit == "input_type":
        assert report["disposition"] == "changed"
    else:
        assert report["disposition"] == "indeterminate"
        assert (
            "original OpenAPI documents" if edit == "legacy" else "outside the routing projection"
        ) in report["reason"]


def test_openapi_json_number_type_change_is_not_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "api.json"
    _write_openapi(path)
    doc = json.loads(path.read_text())
    schema = {"enum": ["NUMBER"]}
    doc["paths"]["/invoices"]["get"]["responses"]["200"]["content"] = {
        "application/json": {"schema": schema}
    }
    text = json.dumps(doc)
    before, after = tmp_path / "before", tmp_path / "after"
    # YAML 1.1 reads the JSON number 1e3 as the string "1e3".
    path.write_text(text.replace('"NUMBER"', "1e3"))
    assert main(["snapshot", str(path), "--source-type", "openapi", "-o", str(before)]) == 0
    path.write_text(text.replace('"NUMBER"', '"1e3"'))
    assert main(["snapshot", str(path), "--source-type", "openapi", "-o", str(after)]) == 0
    status = main(["diff", str(before), str(after), "--check"])
    report = json.loads(capsys.readouterr().out)
    assert status == 1
    assert report["disposition"] == "indeterminate"
