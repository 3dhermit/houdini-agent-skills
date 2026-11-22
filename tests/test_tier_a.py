"""Tier A tests - pure Python, no Houdini. These are what CI can actually run.

Why two tiers: GitHub-hosted runners cannot legally install Houdini without a
SideFX account and a licence redeem code, so anything that needs `hou` must run
either on Jake's machine or a self-hosted runner. Tier A still covers schema
validation, version gating, VEX static lint, registry/metadata hygiene and the
error envelope - roughly the parts most likely to regress on a PR.
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from houdini_skills.errors import SkillFailure, suggest  # noqa: E402
from houdini_skills.registry import discover  # noqa: E402
from houdini_skills.schema import validate  # noqa: E402
from houdini_skills.versions import (MIN_SUPPORTED, check_supported,  # noqa: E402
                                     parse_version, series_range)


def hou_available() -> bool:
    return importlib.util.find_spec("hou") is not None


REAL_ONLY = unittest.skipUnless(hou_available(), "needs hython / a Houdini install")


class TestSchema(unittest.TestCase):
    def test_required_missing_is_structured(self):
        schema = {"type": "object", "required": ["path"], "properties": {"path": {"type": "string"}}}
        with self.assertRaises(SkillFailure) as cm:
            validate({}, schema)
        err = cm.exception.to_result()["error"]
        self.assertEqual(err["kind"], "invalid_input")
        self.assertIn("path", err["message"])

    def test_unknown_key_rejected_with_known_keys(self):
        schema = {"type": "object", "properties": {"path": {"type": "string"}}}
        with self.assertRaises(SkillFailure) as cm:
            validate({"path": "/obj/a", "typo": 1}, schema)
        err = cm.exception.to_result()["error"]
        self.assertIn("path", err["hint"])

    def test_defaults_filled(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer", "default": 7}}}
        self.assertEqual(validate({}, schema), {"n": 7})

    def test_enum_rejects_and_lists_values(self):
        schema = {"type": "object", "properties": {"e": {"type": "string", "enum": ["a", "b"]}}}
        with self.assertRaises(SkillFailure) as cm:
            validate({"e": "c"}, schema)
        self.assertIn("a, b", cm.exception.to_result()["error"]["hint"])

    def test_integer_accepts_whole_float(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
        self.assertEqual(validate({"n": 5.0}, schema)["n"], 5)

    def test_min_max(self):
        schema = {"type": "object", "properties": {"s": {"type": "number", "minimum": 0.05}}}
        with self.assertRaises(SkillFailure):
            validate({"s": 0.001}, schema)


class TestVersions(unittest.TestCase):
    def test_parse(self):
        v = parse_version("22.0.368")
        self.assertEqual((v.major, v.minor, v.build), (22, 0, 368))
        self.assertEqual(v.series, (22, 0))

    def test_floor(self):
        self.assertIsNotNone(check_supported(parse_version("18.5.402"), series_range((19, 5), (22, 0))))

    def test_inside_range(self):
        self.assertIsNone(check_supported(parse_version("20.5.300"), series_range((19, 5), (22, 0))))

    def test_karma_gate_matches_reality(self):
        """Karma exists from H20; the rendering skill must fail loudly on 19.5."""
        rendering = importlib.import_module("skills.rendering.skill")
        self.assertLess(MIN_SUPPORTED, rendering.KARMA_MIN)
        reason = check_supported(parse_version("19.5.584"), rendering.ALL)
        self.assertIsNone(reason, "19.5 is inside the repo floor; the Karma gate is separate")
        self.assertTrue(rendering.KARMA_MIN >= (20, 0))

    def test_suggest(self):
        self.assertEqual(suggest("polybevel", ["polybevel", "grid"])[0], "polybevel")
        self.assertIn("polybevel", suggest("polybevle", ["polybevel", "grid"]))


class TestRegistry(unittest.TestCase):
    EXPECTED = {"sop-automation", "vex-helper", "simulation-tools",
                "rendering", "usd-pipeline", "troubleshooting"}
    REQUIRED_META = ("name", "version", "description", "houdini_versions",
                     "dependencies", "examples", "actions", "sources")

    def setUp(self):
        self.skills = discover()

    def test_all_six_categories_present(self):
        cats = {s.category for s in self.skills.values()}
        self.assertEqual(cats, self.EXPECTED, f"skills/ must hold exactly {sorted(self.EXPECTED)}")

    def test_metadata_hygiene(self):
        for spec in self.skills.values():
            for key in self.REQUIRED_META:
                self.assertIn(key, spec.meta, f"{spec.category}/meta.json missing {key}")
            self.assertTrue(spec.meta["sources"], f"{spec.category} needs a sources list")
            for src in spec.meta["sources"]:
                self.assertIn("license", src, f"{spec.category} source missing license")
                self.assertTrue(src.get("used_for"), f"{spec.category} source must say what was used")

    def test_every_action_has_an_object_schema(self):
        for spec in self.skills.values():
            for action, schema in spec.meta["actions"].items():
                self.assertIsInstance(schema, dict, f"{spec.category}.{action} schema must be an object")
                self.assertEqual(schema.get("type"), "object",
                                 f"{spec.category}.{action} must declare type: object")

    def test_every_action_has_a_handler(self):
        for spec in self.skills.values():
            mod = spec.module()
            handlers = getattr(mod, "_HANDLERS", {})
            for action in spec.meta["actions"]:
                self.assertIn(action, handlers,
                              f"{spec.category}: action {action} declared but not implemented")

    def test_skill_md_present_with_frontmatter(self):
        for spec in self.skills.values():
            path = os.path.join(spec.dir, "SKILL.md")
            self.assertTrue(os.path.isfile(path), f"{spec.category} needs SKILL.md")
            text = open(path, encoding="utf-8").read()
            self.assertTrue(text.startswith("---"), f"{spec.category}/SKILL.md needs frontmatter")
            self.assertIn("description:", text)

    def test_versions_are_json_loadable(self):
        for spec in self.skills.values():
            with open(os.path.join(spec.dir, "meta.json"), encoding="utf-8") as fh:
                raw = json.load(fh)
            self.assertEqual(raw["name"], spec.meta["name"])

    def test_handlers_only_require_keys_the_schema_guarantees(self):
        """A handler may read p["x"] only if x is required or has a schema default.

        prepare() fills defaults, so those are safe; an optional key with no
        default is a KeyError waiting at the call site. sop-automation find/limit
        hit exactly this before the check existed.
        """
        import re
        offenders = []
        for spec in self.skills.values():
            guaranteed = set()
            for schema in spec.meta["actions"].values():
                guaranteed.update(schema.get("required", []))
                for key, ks in (schema.get("properties", {}) or {}).items():
                    if isinstance(ks, dict) and "default" in ks:
                        guaranteed.add(key)
            with open(os.path.join(spec.dir, "skill.py"), encoding="utf-8") as fh:
                src = fh.read()
            keys = set(re.findall(r'\bp\["([a-z_0-9]+)"\]', src))
            keys |= set(re.findall(r'\bpayload\["([a-z_0-9]+)"\]', src))
            for key in sorted(keys - guaranteed):
                offenders.append(f'{spec.category}: p["{key}"]')
            if "prepare(" not in src:
                offenders.append(f"{spec.category}: run() does not call registry.prepare(), "
                                 "so a direct skill.run() skips validation and defaults")
        self.assertEqual(offenders, [], "unguarded payload reads: " + ", ".join(offenders))


class TestCliContract(unittest.TestCase):
    """The CLI contract has to hold from a shell, not just in-process.

    Every expectation here was produced by running the commands on 22.0.368 /
    this machine; if an exit code or error kind changes, this test says so before
    an agent's automation does.
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _cli(self, *args):
        import subprocess
        return subprocess.run([sys.executable, "-m", "houdini_skills.cli", *args],
                              cwd=self.ROOT, capture_output=True, text=True)

    def test_list_is_json_exit_zero(self):
        r = self._cli("--list")
        self.assertEqual(r.returncode, 0)
        self.assertTrue(json.loads(r.stdout)["skills"])

    def test_pure_action_works_without_houdini(self):
        r = self._cli("troubleshooting", "hou_lookup", "--json", '{"name":"parmNames"}')
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        self.assertTrue(data["ok"])
        self.assertFalse(data["exists_in_hou"])

    def test_scene_action_without_houdini_is_structured_not_a_traceback(self):
        r = self._cli("sop-automation", "grid_bevel",
                      "--json", '{"container":"x","size":[1,0,1],"divisions":2}')
        self.assertEqual(r.returncode, 1)
        data = json.loads(r.stdout)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"]["kind"], "houdini_unavailable")
        self.assertNotIn("Traceback", r.stderr,
                         "an expected condition leaked a traceback")

    def test_bad_payload_is_a_structured_error(self):
        r = self._cli("sop-automation", "grid_bevel", "--json", "{not json")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(json.loads(r.stdout)["error"]["kind"], "invalid_json")

    def test_unknown_skill_lists_the_real_ones(self):
        r = self._cli("nope-skill", "go", "--json", "{}")
        self.assertEqual(r.returncode, 1)
        err = json.loads(r.stdout)["error"]
        self.assertEqual(err["kind"], "unknown_skill")
        self.assertIn("sop-automation", err["hint"])

    def test_argparse_misuse_exits_two(self):
        r = self._cli("--not-a-flag")
        self.assertEqual(r.returncode, 2)


class TestSkillTreeCheck(unittest.TestCase):
    """tools/check_skills.py is what CI runs; it has to be right, not just green.

    Regression for the v1.0.0 tag push (2026-11-13): the same walk existed as a
    heredoc in ci.yml, where skills/__pycache__ - created by an earlier build
    step - was counted as a skill folder and failed all three Tier A jobs.
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _tool(self):
        path = os.path.join(self.ROOT, "tools", "check_skills.py")
        spec = importlib.util.spec_from_file_location("check_skills", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def _tree(self, tmp, name, *, complete=True, sources=None):
        d = os.path.join(tmp, name)
        os.makedirs(d)
        if complete:
            with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as fh:
                fh.write("# skill\n")
            with open(os.path.join(d, "skill.py"), "w", encoding="utf-8") as fh:
                fh.write("def run(a, p):\n    return {}\n")
        with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as fh:
            json.dump({"name": name, "actions": {"go": {"description": "x"}},
                       "sources": sources or []}, fh)
        return d

    def test_caches_and_hidden_dirs_are_not_skills(self):
        import tempfile
        tool = self._tool()
        with tempfile.TemporaryDirectory() as tmp:
            self._tree(tmp, "good-skill")
            os.makedirs(os.path.join(tmp, "__pycache__"))
            with open(os.path.join(tmp, "__pycache__", "x.pyc"), "wb") as fh:
                fh.write(b"\x00")
            os.makedirs(os.path.join(tmp, ".vcs"))
            self.assertEqual(tool.check_complete(tmp), [])
            self.assertEqual(tool.check_licences(tmp), [])
            self.assertEqual(len(tool.candidate_dirs(tmp)), 1)

    def test_incomplete_skill_is_named(self):
        import tempfile
        tool = self._tool()
        with tempfile.TemporaryDirectory() as tmp:
            self._tree(tmp, "half-skill", complete=False)
            problems = tool.check_complete(tmp)
            self.assertEqual(len(problems), 1)
            self.assertIn("half-skill", problems[0])
            self.assertIn("SKILL.md", problems[0])

    def test_non_permissive_source_is_an_offender(self):
        import tempfile
        tool = self._tool()
        with tempfile.TemporaryDirectory() as tmp:
            self._tree(tmp, "skill-a", sources=[{"repo": "x/y", "license": None,
                                                 "used_for": "code"}])
            self._tree(tmp, "skill-b", sources=[{"repo": "x/z", "license": None,
                                                 "used_for": "NOTHING (reviewed)"}])
            offenders = tool.check_licences(tmp)
            self.assertEqual(len(offenders), 1, "the reviewed-and-unused entry "
                                                "must not be flagged")
            self.assertIn("x/y", offenders[0])

    def test_the_real_tree_passes_with_caches_present(self):
        """Exactly the CI condition: the walk runs after something imported skills/."""
        import tempfile
        tool = self._tool()
        cache = os.path.join(self.ROOT, "skills", "__pycache__")
        os.makedirs(cache, exist_ok=True)
        try:
            self.assertEqual(tool.check_complete(os.path.join(self.ROOT, "skills")), [])
            self.assertEqual(tool.check_licences(os.path.join(self.ROOT, "skills")), [])
            self.assertEqual(tool.main([os.path.join(self.ROOT, "skills")]), 0)
        finally:
            for f in os.listdir(cache):
                os.remove(os.path.join(cache, f))
            os.rmdir(cache)


class TestKnowledgeBase(unittest.TestCase):
    """The KB is only useful if its regexes compile and still fire on real text."""

    def _troub(self):
        from skills import import_skill_module
        return import_skill_module("troubleshooting")

    def test_every_entry_has_a_compiling_match(self):
        import re
        troub = self._troub()
        for entry in troub.KNOWLEDGE_BASE:
            self.assertTrue(entry.get("id"), "KB entry without an id")
            self.assertTrue(entry.get("cause") and entry.get("fix"),
                            f"{entry['id']}: cause/fix missing")
            try:
                re.compile(entry["match"])
            except re.error as exc:
                self.fail(f"{entry['id']}: match does not compile: {exc}")

    def test_the_h22_findings_fire_on_real_error_text(self):
        """Each entry added for a 22.0.368 defect must hit the message it describes."""
        troub = self._troub()
        by_id = {e["id"]: e for e in troub.KNOWLEDGE_BASE}
        cases = {
            "rop-frame-parm-ignores-plain-set":
                "karma renders $FSTART to $FEND, not the range I set",
            "menu-eval-is-index-rawvalue-is-label":
                "drift reported for type: expected 'float', kept 0",
            "volume-sop-has-no-voxelsize":
                "volume1 has no parm voxelsize",
            "pyrosource-has-no-snippet-parm":
                "AttributeError: 'SopNode' object has no attribute snippet for pyrosource1",
            "hou-volume-prim-has-no-field-accessor":
                "AttributeError: 'Volume' object has no attribute 'fieldNames'",
        }
        for kid, text in cases.items():
            self.assertIn(kid, by_id, f"KB entry {kid} was dropped")
            self.assertRegex(text, by_id[kid]["match"])


class TestPayloadKnobAudit(unittest.TestCase):
    """A schema key nothing reads is a knob an agent believes it turned.

    v1.0.0 shipped three of them: `simulation-tools pyro` advertised `cache_dir`
    and `resolution_scale` (and on 22.0.368 the Pyro Solver SOP has no resolution
    or cache-path parm among its 670 parms to bind them to), and
    `rendering configure` advertised `path` ("geometry or LOP to render") while
    nothing read it. The audit is the guard; these tests pin the guard itself.
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _tool(self):
        path = os.path.join(self.ROOT, "tools", "check_payload_knobs.py")
        spec = importlib.util.spec_from_file_location("check_payload_knobs", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def _fixture(self, tmp, skill_src, props):
        d = os.path.join(tmp, "skills", "fake")
        os.makedirs(d)
        with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as fh:
            json.dump({"name": "fake", "actions": {"go": {"properties": props}}}, fh)
        with open(os.path.join(d, "skill.py"), "w", encoding="utf-8") as fh:
            fh.write(skill_src)
        return tmp

    def test_repo_ships_no_unread_knobs(self):
        problems = self._tool().check(pathlib.Path(self.ROOT))
        self.assertEqual(problems, [], "declared knobs nothing reads: %s" % problems)

    def test_lie_is_flagged(self):
        tool = self._tool()
        with tempfile.TemporaryDirectory() as tmp:
            self._fixture(tmp, 'def _go(s, p):\n    return {"ok": True}\n'
                               '_HANDLERS = {"go": _go}\n',
                          {"path": {"type": "string"}, "size": {"type": "number"}})
            problems = tool.check(pathlib.Path(tmp))
        text = "\n".join(problems)
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("declares 'path'", text)
        self.assertIn("declares 'size'", text)

    def test_indirection_counts_as_reading(self):
        tool = self._tool()
        src = ('def _go(s, p):\n    return _inner(s, p)\n\n'
               'def _inner(s, p):\n    return {"path": p["path"]}\n\n'
               '_HANDLERS = {"go": _go}\n')
        with tempfile.TemporaryDirectory() as tmp:
            self._fixture(tmp, src, {"path": {"type": "string"}})
            self.assertEqual(tool.check(pathlib.Path(tmp)), [])

    def test_missing_handler_mapping_is_flagged(self):
        # Without _HANDLERS the audit cannot follow action -> code at all, so it
        # must say so instead of reporting a clean tree.
        tool = self._tool()
        with tempfile.TemporaryDirectory() as tmp:
            self._fixture(tmp, 'def run(a, p):\n    return {}\n',
                          {"path": {"type": "string"}})
            problems = tool.check(pathlib.Path(tmp))
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("no _HANDLERS entry", problems[0])


def _load_exporter():
    path = os.path.join(ROOT, "tools", "export_hermes_skills.py")
    spec = importlib.util.spec_from_file_location("export_hermes_skills", path)
    assert spec is not None and spec.loader is not None, path
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _frontmatter(text: str) -> dict:
    """Flat `key: value` read of a SKILL.md header - enough to check the Hermes rules
    without a YAML dependency (CI runs stdlib only)."""
    assert text.startswith("---\n"), "frontmatter must start at byte 0"
    head = text[4:text.index("\n---\n", 4)]
    out = {}
    for line in head.splitlines():
        if line and not line.startswith(" ") and ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


class TestHermesExport(unittest.TestCase):
    """tools/export_hermes_skills.py turns repo skills into Hermes skills.

    Hermes pays for each description on every turn and caps the index at 60 chars;
    the repo's own SKILL.md descriptions run 150-180. A copy would also drift, so
    the exporter is the sync and --check is the drift alarm.
    """

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_exporter()

    def _export(self, dest, *extra):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = self.mod.main(["--dest", dest, "--hython", "HYTHON_X", *extra])
        return code, buf.getvalue()

    def test_every_skill_has_a_hermes_identity_inside_the_index_rules(self):
        self.assertEqual(sorted(self.mod.HERMES), sorted(discover()))
        names = [v["name"] for v in self.mod.HERMES.values()]
        self.assertEqual(len(names), len(set(names)))
        for repo_name, ident in self.mod.HERMES.items():
            with self.subTest(skill=repo_name):
                self.assertRegex(ident["name"], r"^houdini-[a-z0-9-]+$")
                self.assertLessEqual(len(ident["name"]), 64)
                self.assertLessEqual(len(ident["description"]), 60, ident["description"])
                self.assertTrue(ident["description"].endswith("."))

    def test_render_carries_every_action_and_valid_frontmatter(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "skills", "houdini-agent-skills")
            code, out = self._export(dest)
            self.assertEqual(code, 0, out)
            for repo_name, spec in discover().items():
                ident = self.mod.HERMES[repo_name]
                sdir = os.path.join(dest, ident["name"])
                skill_md = pathlib.Path(os.path.join(sdir, "SKILL.md")).read_text(encoding="utf-8")
                ref = pathlib.Path(os.path.join(sdir, "references", "actions.md")).read_text(encoding="utf-8")
                fm = _frontmatter(skill_md)
                with self.subTest(skill=repo_name):
                    self.assertEqual(fm["name"], ident["name"])
                    self.assertEqual(fm["description"], ident["description"])
                    self.assertEqual(fm["version"], spec.meta["version"])
                    self.assertIn("HYTHON_X", skill_md)
                    self.assertNotIn("['", skill_md.split("## How to Run")[0],
                                     "a list leaked into prose as a Python repr")
                    for action in spec.meta["actions"]:
                        self.assertIn(f"| `{action}` |", skill_md)
                        self.assertIn(f"## `{action}`", ref)
                    self.assertTrue(os.path.isfile(os.path.join(sdir, self.mod.MARKER)))

    def test_check_is_green_after_export_and_red_after_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "skills", "houdini-agent-skills")
            self.assertEqual(self._export(dest)[0], 0)
            self.assertEqual(self._export(dest, "--check")[0], 0)
            victim = os.path.join(dest, "houdini-vex-helper", "SKILL.md")
            with open(victim, "a", encoding="utf-8") as fh:
                fh.write("\nhand edit\n")
            code, out = self._export(dest, "--check")
            self.assertEqual(code, 1)
            self.assertIn("houdini-vex-helper", out)

    def test_never_overwrites_a_folder_it_did_not_create(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "skills", "houdini-agent-skills")
            mine = os.path.join(dest, "houdini-rendering")
            os.makedirs(mine)
            with open(os.path.join(mine, "SKILL.md"), "w", encoding="utf-8") as fh:
                fh.write("someone else's skill")
            code, out = self._export(dest)
            self.assertEqual(code, 1)
            self.assertIn("REFUSED houdini-rendering", out)
            self.assertEqual(pathlib.Path(os.path.join(mine, "SKILL.md")).read_text(encoding="utf-8"),
                             "someone else's skill")

    def test_exporter_bakes_in_no_personal_names(self):
        src = pathlib.Path(os.path.join(ROOT, "tools", "export_hermes_skills.py")).read_text(encoding="utf-8")
        self.assertNotIn("Jake", src)


if __name__ == "__main__":
    unittest.main()
