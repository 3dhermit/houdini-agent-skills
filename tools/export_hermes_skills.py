"""Render this repo's skills as installable Hermes Agent skills.

    python tools/export_hermes_skills.py --dest <hermes skills dir>/houdini-agent-skills
    python tools/export_hermes_skills.py --dest <same dir> --check     # exit 1 if stale

Why an exporter instead of copying skills/<name>/ across:

- Hermes indexes a skill by its frontmatter and pays for the description on every
  turn, so its index caps descriptions at 60 chars. This repo's SKILL.md descriptions
  are trigger paragraphs (150-180 chars) written for the repo's own registry.
- `rendering` and `troubleshooting` are fine names inside this repo and far too
  generic in a 150-skill Hermes index, so every export is prefixed `houdini-`.
- A copy drifts silently. Re-running the exporter is the sync, and `--check` turns
  drift into a non-zero exit.

Each exported skill holds SKILL.md (Hermes frontmatter, a generated How to Run and
Actions section, then the repo SKILL.md body verbatim) and references/actions.md
(every action's JSON schema). The code is NOT copied: the How to Run section points
at the repo root the exporter ran from, so the installed skill always calls the
code that the tests just exercised. EXPORTED_FROM.json marks a directory as ours;
a destination directory without it is never overwritten.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

MARKER = "EXPORTED_FROM.json"

# Hermes-facing identity per repo skill. Descriptions follow the Hermes index rule:
# <= 60 chars, one sentence, ends with a period (tests/test_tier_a.py pins this).
HERMES = {
    "sop-automation": {
        "name": "houdini-sop-automation",
        "description": "Use when building or inspecting Houdini SOP networks.",
        "tags": ["houdini", "sops", "procedural", "hou"],
    },
    "vex-helper": {
        "name": "houdini-vex-helper",
        "description": "Use when writing or compile-checking Houdini VEX.",
        "tags": ["houdini", "vex", "wrangle", "lint"],
    },
    "simulation-tools": {
        "name": "houdini-simulation-tools",
        "description": "Use when setting up Houdini Pyro, RBD or FLIP sims.",
        "tags": ["houdini", "pyro", "rbd", "flip", "simulation"],
    },
    "rendering": {
        "name": "houdini-rendering",
        "description": "Use when configuring a Houdini Karma render ROP.",
        "tags": ["houdini", "karma", "rendering", "rop"],
    },
    "usd-pipeline": {
        "name": "houdini-usd-pipeline",
        "description": "Use when exporting Houdini geometry to USD on disk.",
        "tags": ["houdini", "usd", "solaris", "lop"],
    },
    "troubleshooting": {
        "name": "houdini-troubleshooting",
        "description": "Use when a Houdini node is red or a hou name is refused.",
        "tags": ["houdini", "debugging", "errors", "hou"],
    },
}

# Hermes skills the exported ones lean on; listed only if present at the destination.
RELATED_IF_PRESENT = ["houdini-live-mcp", "houdini-mcp"]


def _split_frontmatter(text: str) -> tuple[str, str]:
    if not text.startswith("---"):
        return "", text
    end = text.find("\n---", 3)
    if end < 0:
        return "", text
    body = text[end + 4:]
    return text[3:end], body.lstrip("\n")


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", timeout=20).stdout.strip()
    except Exception:  # noqa: BLE001 - provenance is best-effort, never fatal
        return ""


def _knobs(schema: dict) -> tuple[list[str], list[str]]:
    props = sorted((schema.get("properties") or {}))
    req = list(schema.get("required") or [])
    return [k for k in props if k in req], [k for k in props if k not in req]


def _how_to_run(skill: str, root: str, example_action: str, hython: str) -> str:
    root_fwd = root.replace("\\", "/")
    return f"""## How to Run

The code lives in the houdini-agent-skills repo at `{root_fwd}`; this skill only
documents it. Every action answers with the same JSON envelope on stdout:
`{{"ok": true, ...}}` or `{{"ok": false, "error": {{"kind", "message", "hint", ...}}}}`.

**Live GUI session (the user's open scene)** - through the Houdini MCP's
`execute_python` (it needs a `justification`). Purge stale modules first, or a
long-running Houdini keeps serving yesterday's code:

```python
import sys; sys.path.insert(0, r'{root_fwd}'); [sys.modules.pop(k) for k in list(sys.modules) if k.split('.')[0] in ('houdini_skills', 'skills')]; from houdini_skills import cli; cli.main(['{skill}', '{example_action}', '--json', '{{}}'])
```

**Headless, real cooks** - `terminal`, from the repo root:

```bash
cd "{root_fwd}" && "{hython}" -m houdini_skills.cli {skill} {example_action} --json '{{}}'
```

**No Houdini at all** - `python -m houdini_skills.cli --list`, `--schema {skill}`;
`vex-helper lint` and `troubleshooting` diagnosis also work. Scene actions answer
`houdini_unavailable` instead of pretending.
"""


def _actions_section(skill: str, actions: dict) -> str:
    rows = ["## Actions", "",
            f"Full JSON schemas: `references/actions.md`, or "
            f"`python -m houdini_skills.cli --schema {skill}`.", "",
            "| action | required | optional |", "|---|---|---|"]
    for action in sorted(actions):
        req, opt = _knobs(actions[action])
        rows.append(f"| `{action}` | {', '.join(req) or '-'} | {', '.join(opt) or '-'} |")
    return "\n".join(rows) + "\n"


def _house_rules(created_nodes_note: bool) -> str:
    lines = ["## Rules that keep the scene safe", "",
             "- Read the result envelope, not the request: values come back as `kept`/`eval`"
             " read-backs and `drift`; trust those over what you asked for.",
             "- Never save the user's .hip from a skill call; a versioned save-as is a human"
             " decision.",
             "- A refusal's `hint` carries real suggestions from the running build"
             " (`closest: ...`); use them instead of guessing a new name."]
    if created_nodes_note:
        lines.append("- Undo exactly what a call made: destroy the returned `created_nodes`"
                     " deepest-path-first, then confirm the node count matches the count from"
                     " before the call.")
    return "\n".join(lines) + "\n"


def render(dest_root: str, hython: str = "<Houdini>/bin/hython") -> dict[str, dict[str, str]]:
    """Return {hermes_name: {relative_path: content}} for every repo skill."""
    from houdini_skills.registry import discover

    related = [r for r in RELATED_IF_PRESENT if _exists_somewhere(dest_root, r)]

    out: dict[str, dict[str, str]] = {}
    skills = discover()
    missing = sorted(set(skills) - set(HERMES))
    if missing:
        raise SystemExit(f"no Hermes identity for: {', '.join(missing)} - add them to HERMES")
    for repo_name in sorted(skills):
        spec = skills[repo_name]
        meta = spec.meta
        ident = HERMES[repo_name]
        actions = meta.get("actions", {})
        example = _example_action(actions)
        _, body = _split_frontmatter(pathlib.Path(os.path.join(spec.dir, "SKILL.md")).read_text(encoding="utf-8"))
        fm = [
            "---",
            f"name: {ident['name']}",
            f"description: \"{ident['description']}\"",
            f"version: {meta.get('version', '0.1.0')}",
            "author: houdini-agent-skills contributors, Hermes Agent",
            "license: MIT",
            "platforms: [linux, macos, windows]",
            "metadata:",
            "  hermes:",
            f"    tags: [{', '.join(ident['tags'])}]",
        ]
        if related:
            fm.append(f"    related_skills: [{', '.join(related)}]")
        fm.append("---")
        verified = meta.get("verified_on", "?")
        verified = ", ".join(verified) if isinstance(verified, list) else str(verified)
        floor = meta.get("houdini_versions", [])
        floor = ", ".join(floor) if isinstance(floor, list) else str(floor)
        skill_md = "\n".join(fm) + "\n\n" + "\n".join([
            f"# Houdini {repo_name.replace('-', ' ')} (houdini-agent-skills `{repo_name}`)",
            "",
            f"Generated by `tools/export_hermes_skills.py` - edit the repo, then re-export."
            f" Verified on Houdini **{verified}**; declared range {floor}.",
            "",
            _how_to_run(repo_name, ROOT, example, hython.replace("\\", "/")),
            _actions_section(repo_name, actions),
            _house_rules("created_nodes" in json.dumps(meta) or repo_name != "troubleshooting"),
            "## Skill reference",
            "",
            "Below is the repo's own SKILL.md body. Paths in it are relative to the repo root.",
            "",
            body.rstrip() + "\n",
        ])
        ref = [f"# {ident['name']} action schemas", "",
               f"Generated from `skills/{repo_name}/meta.json`.", ""]
        for action in sorted(actions):
            ref += [f"## `{action}`", "", "```json",
                    json.dumps(actions[action], indent=2, sort_keys=True), "```", ""]
        out[ident["name"]] = {"SKILL.md": skill_md,
                              os.path.join("references", "actions.md"): "\n".join(ref)}
    return out


def _example_action(actions: dict) -> str:
    """Prefer a read-only action for the copy-paste example."""
    for cand in ("version_report", "list_templates", "list_engines", "probe_types",
                 "list_types", "inspect", "verify"):
        if cand in actions:
            return cand
    return sorted(actions)[0]


def _exists_somewhere(dest_root: str, skill_name: str) -> bool:
    """Is a skill folder with this name anywhere in the destination's skills tree?"""
    tree = os.path.dirname(os.path.abspath(dest_root))
    for _dp, dns, _fns in os.walk(tree):
        if skill_name in dns:
            return True
    return False


def _marker(repo_name_for: str) -> str:
    return json.dumps({
        "source": "houdini-agent-skills",
        "repo_root": ROOT.replace("\\", "/"),
        "commit": _git("rev-parse", "HEAD"),
        "dirty": bool(_git("status", "--porcelain")),
        "skill": repo_name_for,
    }, indent=2) + "\n"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "Export skills for Hermes.").splitlines()[0])
    p.add_argument("--dest", required=True,
                   help="directory that will hold one folder per exported skill")
    p.add_argument("--check", action="store_true",
                   help="compare instead of writing; exit 1 when anything is stale")
    p.add_argument("--hython", default=os.environ.get("HYTHON", "<Houdini>/bin/hython"),
                   help="hython path written into How to Run (default: $HYTHON)")
    a = p.parse_args(argv)

    rendered = render(a.dest, a.hython)
    reverse = {v["name"]: k for k, v in HERMES.items()}
    stale, written, refused = [], [], []
    for name, files in sorted(rendered.items()):
        sdir = os.path.join(a.dest, name)
        if os.path.isdir(sdir) and not os.path.isfile(os.path.join(sdir, MARKER)):
            refused.append(name)
            continue
        for rel, content in files.items():
            path = os.path.join(sdir, rel)
            current = pathlib.Path(path).read_text(encoding="utf-8") if os.path.isfile(path) else None
            if current == content:
                continue
            if a.check:
                stale.append(f"{name}/{rel}")
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(content)
            written.append(f"{name}/{rel}")
        if not a.check:
            with open(os.path.join(sdir, MARKER), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(_marker(reverse[name]))

    orphans = []
    if os.path.isdir(a.dest):
        for d in sorted(os.listdir(a.dest)):
            if d not in rendered and os.path.isfile(os.path.join(a.dest, d, MARKER)):
                orphans.append(d)

    for name in refused:
        print(f"REFUSED {name}: exists without {MARKER} - not ours, left untouched",
              file=sys.stderr)
    for d in orphans:
        print(f"ORPHAN {d}: exported earlier, no longer in the repo - remove it by hand",
              file=sys.stderr)
    if a.check:
        if stale or refused:
            print("stale: " + ", ".join(stale) if stale else "stale: -", file=sys.stderr)
            return 1
        print(f"hermes export current: {len(rendered)} skill(s) at {a.dest}")
        return 0
    print(f"exported {len(rendered)} skill(s) to {a.dest}: "
          f"{len(written)} file(s) written, {len(rendered) * 2 - len(written)} unchanged")
    return 1 if refused else 0


if __name__ == "__main__":
    raise SystemExit(main())
