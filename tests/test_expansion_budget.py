"""$ref expansion budget: pathological cross-referencing fails loudly."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from lcdiff import cli, openapi  # noqa: E402

FX = os.path.join(os.path.dirname(__file__), "fixtures")


def _fanout_doc(factor, depth):
    """Nested schema where every level references the next `factor` times."""
    schemas = {"Leaf": {"type": "string"}}
    for level in range(depth, 0, -1):
        if level == depth:
            target = "#/components/schemas/Leaf"
        else:
            target = "#/components/schemas/L%d" % (level + 1)
        schemas["L%d" % level] = {
            "type": "object",
            "properties": {"p%d" % i: {"$ref": target} for i in range(factor)},
        }
    return {
        "openapi": "3.0.3",
        "info": {"title": "fanout", "version": "1.0"},
        "paths": {"/fan": {"get": {"responses": {"200": {
            "description": "ok",
            "content": {"application/json": {"schema": {
                "type": "object",
                "properties": {"root": {"$ref": "#/components/schemas/L1"}},
            }}},
        }}}}},
        "components": {"schemas": schemas},
    }


def _fanout_yaml(factor, depth):
    """The same nested fan-out, written as YAML text."""
    lines = [
        "openapi: 3.0.3",
        "info:",
        "  title: fanout",
        "  version: '1.0'",
        "paths:",
        "  /fan:",
        "    get:",
        "      responses:",
        "        '200':",
        "          description: ok",
        "          content:",
        "            application/json:",
        "              schema:",
        "                type: object",
        "                properties:",
        "                  root:",
        "                    $ref: '#/components/schemas/L1'",
        "components:",
        "  schemas:",
        "    Leaf:",
        "      type: string",
    ]
    for level in range(1, depth + 1):
        if level == depth:
            target = "#/components/schemas/Leaf"
        else:
            target = "#/components/schemas/L%d" % (level + 1)
        lines.append("    L%d:" % level)
        lines.append("      type: object")
        lines.append("      properties:")
        for i in range(factor):
            lines.append("        p%d:" % i)
            lines.append("          $ref: '%s'" % target)
    return "\n".join(lines) + "\n"


def _write(text, suffix):
    fd, path = tempfile.mkstemp(suffix=suffix)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path


def _write_json(doc):
    return _write(json.dumps(doc), ".openapi.json")


def _baseline(tmp):
    bpath = os.path.join(tmp, "b.json")
    code, _, err = run_cli(["observe", "--har",
                            os.path.join(FX, "clean.har"), "--out", bpath])
    assert code == 0, err
    return bpath


def run_cli(argv):
    import io
    from contextlib import redirect_stderr, redirect_stdout
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class ExpansionBudgetCap(unittest.TestCase):
    def test_over_budget_spec_fails_with_named_error(self):
        path = _write_json(_fanout_doc(10, 5))  # ~111k materialised fields
        spec = openapi.load_spec(path)
        with self.assertRaises(openapi.IncompleteInputError) as ctx:
            openapi.spec_endpoints(spec)
        msg = str(ctx.exception)
        self.assertIn(str(openapi.MAX_RESOLVED_FIELDS), msg)
        self.assertIn("resolved fields", msg)

    def test_over_budget_cli_exits_2_without_traceback(self):
        path = _write_json(_fanout_doc(10, 5))
        tmp = tempfile.mkdtemp()
        bpath = _baseline(tmp)
        code, out, err = run_cli(["diff", "--baseline", bpath, "--spec", path])
        self.assertEqual(code, 2)
        self.assertIn("error:", err)
        self.assertIn(str(openapi.MAX_RESOLVED_FIELDS), err)
        self.assertNotIn("Traceback", err)
        self.assertNotIn("No drift", out)

    def test_just_under_budget_still_resolves(self):
        path = _write_json(_fanout_doc(10, 4))  # ~11k materialised fields
        spec = openapi.load_spec(path)
        endpoints = openapi.spec_endpoints(spec)
        fields = endpoints[("GET", "/fan")]["200"]
        self.assertIn("root.p0.p0.p0.p0", fields)
        self.assertEqual(len([p for p in fields if p.endswith(".p9")]),
                         1 + 10 + 100 + 1000)

    def test_just_under_budget_cli_still_diffs(self):
        path = _write_json(_fanout_doc(10, 4))
        tmp = tempfile.mkdtemp()
        bpath = _baseline(tmp)
        code, out, err = run_cli(["diff", "--baseline", bpath, "--spec", path])
        self.assertEqual(code, 0, err)
        self.assertIn("Not observed in traffic", out)
        self.assertIn("GET /fan", out)

    def test_yaml_path_shares_the_same_budget(self):
        path = _write(_fanout_yaml(10, 5), ".openapi.yaml")
        spec = openapi.load_spec(path)
        with self.assertRaises(openapi.IncompleteInputError) as ctx:
            openapi.spec_endpoints(spec)
        self.assertIn(str(openapi.MAX_RESOLVED_FIELDS), str(ctx.exception))

    def test_yaml_and_json_under_cap_resolve_equivalently(self):
        jpath = _write_json(_fanout_doc(4, 3))
        ypath = _write(_fanout_yaml(4, 3), ".openapi.yaml")
        json_endpoints = openapi.spec_endpoints(openapi.load_spec(jpath))
        yaml_endpoints = openapi.spec_endpoints(openapi.load_spec(ypath))
        self.assertEqual(json_endpoints, yaml_endpoints)
        self.assertIn("root.p3.p3.p3", json_endpoints[("GET", "/fan")]["200"])

    def test_flat_schema_with_many_fields_counts(self):
        schema = {"type": "object", "properties": {
            "f%d" % i: {"type": "string"} for i in range(
                openapi.MAX_RESOLVED_FIELDS + 1)}}
        with self.assertRaises(openapi.IncompleteInputError):
            openapi.documented_fields({}, schema)

    def test_budget_boundary_is_exact(self):
        budget = openapi.ExpansionBudget(limit=3)
        budget.spend(3)
        self.assertEqual(budget.used, 3)
        with self.assertRaises(openapi.IncompleteInputError):
            budget.spend(1)
