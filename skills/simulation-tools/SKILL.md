---
name: simulation-tools
description: Use when standing up Pyro/RBD/FLIP setups, frame ranges and File Cache paths in Houdini - with version-discovered node names and honest "not simulated yet" reporting.
houdini_versions: 19.5 - 22.0
verified_on: 22.0.368
---

# Simulation tools

Builds the **container, the source and the energy**, then stops and tells you
what it did not do. It never claims a sim ran.

## When to trigger
"set up a pyro sim", "fracture this column and let it fall", "cache the sim to disk".

## Actions
| action | what it builds |
|---|---|
| `pyro` | Sphere -> **Volume SOP field `density`** (`name`/`type`/`rank`/`initialval1`/`divsize`, all read back) -> **Pyro Solver SOP** on input 0 (`Sources`). Payload keys: `container, frames, source_radius, voxel_size, density` |
| `rbd_fall` | box -> scatter sites -> Voronoi fracture -> xform (lean + lift) -> RBD Pack; the Bullet solver is deliberately **not** created (cooking it runs a sim) |
| `flip` | sphere -> scatter -> FLIP Source -> **FLIP Solver SOP** + frame range |
| `cache_sop` | File Cache SOP below any SOP, with path/frame parms bound by discovery |
| `set_frame_range` | global timeline range |
| `probe_types` | which sim object types exist on this exact build |

```bash
hython -m houdini_skills.cli simulation-tools rbd_fall \
  --json '{"container":"asm_rbd","frames":[1,100],"voronoi_points":60,"lean_degrees":16}'
```

## Pyro source: where 22.0.368 actually accepts fuel

`pyrosource` is **not** in the chain, and that is a build fact rather than a style
choice (everything below was read off a fresh node):

* `pyrosource` has no `snippet` parm. v1.0.0 wrote a density wrangle into one behind a
  `hasattr` guard: the write was skipped and the payload reported the source as
  configured.
* fed a volume, it outputs **0 prims / 1 point** carrying `P` and `pscale` — points,
  not fuel. Its `mode` menu is `('0','1','2')` and `densityattrib` defaults to
  `scattering_density`.
* the SOP `pyrosolver` has 670 parms and none is a resolution, cache-path or dop-path
  parm, so `voxel_size` is bound where it exists — the Volume SOP's `divsize` — and the
  removed v1 knobs `resolution_scale`/`cache_dir` never had a home.
* density is therefore a Volume SOP field: `name` = `density`, `type` = float,
  `rank` = scalar, filled by `initialval1`.

What the payload still cannot prove: the voxel **values**. `hou.Volume` exposes no
`fieldNames()`, `volumePrimitive()` or `volumefields()` on this build, so `pyro`
returns a `not_verified` list saying the field was configured by parm read-back and
never read as data. Do not let that become a claim that density was sampled.
## The physics rule this skill exists to enforce

Fractured pieces that start **upright, resting on the ground, with no velocity**
will sit still forever - and that is *correct*. If a collapse "did not work",
check the sourcing before blaming the solver. `rbd_fall` therefore always
supplies potential energy (`lean_degrees`, `drop_distance`) and reports it.

## Parm names moved since 19.5 — bind, then read the effect back

Verified on 22.0.368 by reading parms off live nodes:

| 19.5 habit | 22.0.368 | Effect of the stale name |
|---|---|---|
| `xform` `rotatex` | tuples `t`/`r`/`s`, children `rx`/`ty` | the lean never applied; the column sat upright and looked like a solver bug |
| `scatter` `number` | `npts` (mode menu `generateby` → `bydensity`, `countperprimitive`, `texturespace`) | fracture sites scattered at default density: 11,067 prims instead of 20 |
| `scatter` `stdswitcher` | absent | — |

`node.parm("rotatex")` returns `None`, so a `_set()` that returns `False` failed
**silently**. That is why `rbd_fall` now answers three questions in its payload:

- `knobs` — which parm name each intent actually bound, and `unbound` if none matched;
- `site_points` — the real point count at the scatter output (what the fracture
  actually sees), next to `site_count_requested`;
- `bounds_after_energy` — framed bounds after the lean/lift, so the energy is proven
  by geometry, not by a `set()` call.

## Node names are discovered, not assumed
`_resolve_sop_type` tries candidate names (`pyrosolver`, `rbdmaterialfracture`, ...)
against the **real SOP type list of the container you named**, and fails with the
names that do exist. That converts "wrong node type" from a silent cook failure into
a readable error.

## The SOP solvers are self-contained — no dopnet (22.0.368)

A live run caught `flip` creating a dopnet whose only child was `file_output` and
then reporting `dop_link: unresolved`. The dopnet was never wired to anything,
because the SOP-level solvers have **no dop-related parm at all** — probed instance
parm names for `doppath`, `simroot`, `dopnet`, `outputdop`: all absent. They run the
sim themselves and cache through `cacheenabled` / `cachemaxsize` / `checkpoint_*` /
`explicitcache*`. They are gone from the builders.

Each builder now returns `solver_wiring`, read off the live node:

| solver | `input_labels` (input 0 first) |
|---|---|
| `pyrosolver` | Sources, Collision Geometry/Volumes |
| `flipsolver` | Sources, Container, Collisions, Boundary Flow |
| `rbdbulletsolver` | Geometry, Constraint Geometry, Proxy Geometry, Collision Geometry, Guide Sim |

The builders wire **only** input 0 (Sources / Geometry) and say so in `not_done`.
Container and collision plugs stay empty rather than being guessed at.

### Reading a FLIP chain back without calling it broken

Per-node counts from a live 22.0.368 run (`site_count: 30`):

| node | prims | points | note |
|---|---|---|---|
| `flip_src` (sphere) | 1 | 1 | bounds ±0.5 prove `rad` = 0.5 was kept |
| `flip_points` (scatter) | 0 | **30** | this is where the seed count is real |
| `flip_source` | 1 (type **VDB**) | 1 | correct: it emits one source volume, not 30 particles |
| `flip_solver` | — | — | `geometry()` is **None** until stepped |

`source_stats` now carries `prim_types` plus a `source_stats_note` saying exactly
this, so `{'VDB': 1}` cannot be misread as lost geometry.

`probe_types` searches **every** category via `hou.nodeTypeCategories()`
(`Chop, ChopNet, Cop, Cop2, CopNet, Data, Director, Dop, Driver, Lop, Manager,
Object, Shop, Sop, Top, TopNet, Vop, VopNet`) and labels each hit. Searching only
`/obj` said pyro does not exist; on 22.0.368 there are 3 Dop, 14 Sop, 36 Cop,
23 Vop, 3 Shop and 71 Data types containing `pyro`.

## Undo what an action made
Builder results include `created_nodes` - every path the action created, including
nodes outside the container you named (the `/obj/<container>` geo itself, an `/out`
ROP, a LOP in `/stage`). Destroy that list, deepest path first, to leave a shared
scene exactly as it was. Prove it by node count:
`len(hou.node("/").allSubChildren())` before == after.

`parm_report` in each build result is a **read-back**, not an echo: `{parm,
requested, kept}`. `sphere.parm("rad")` is `None` because `rad` is a ParmTuple, so
the old direct set did nothing; `_set_radius` writes the tuple and reports
`kept: [0.5, 0.5, 0.5]`.

## Explicit non-claims (v1)
- Does **not** advance the timeline or step a solver. Drive frames from the GUI
  or the MCP bridge; `not_done` in every result says so.
- Does **not** wire anything beyond the solver's input 0, and does not author a DOP
  graph — on 22.0.368 these solvers do not have one to wire.
- A prim count is not a piece count. `source_prims` is primitives;
  `source_pieces_by_name` counts distinct `@name` values (or `None`, which means
  "nothing declares pieces yet" — not "one piece").

## RBD glue & recursive fracture (live-verified 22.0.368, scene EX_RBDmat)

Hand-driven lessons from a leaning fractured pillar + `rbdbulletsolver` wrapper HDA.
Numbered 1–3 are stacked failure modes (each masked the next):

1. **Stale constraint lines.** `rbdmaterialfracture`/`rbdconcretefracture`
   `CONSTRAINT_NETWORK` output ships with pt `P`,`name`,`parentpiece` and pr
   `_iteridx`,`restlength` only — NO `constraint_name`. Stamp it with an
   `attribcreate::2.0` (class 1 prim, type 3 string) into the solver's Constraint
   Geometry input; the string MUST equal the relationship DOP's Data Name inside the
   wrapper (`constraints/Glue` → `Glue`). Add a second attrib `constraint_type` =
   `all` so joints resist rotation (position-only glue lets leaning columns sag/snap).
2. **Double transform via the `xform` string attribute.** An xform SOP with
   `outputmerge`/`outputattrib` bakes the transform into P *and* writes an `xform`
   string attrib; `rbdbulletsolver`'s dopimport applies it AGAIN (objects teleport
   ~pivot distance at f2, every constraint snaps). Strip it before the solver with
   `attribdelete` (`ptdel`/`primdel`/`vtxdel`/`dtldel` — there is no `strdel`).
3. **Frozen dopnet replay.** A dopnet SOP with `stdswitcher1=2` loads sim data from
   disk (`playfilesname`), so re-wiring and `resetsim` change NOTHING — identical
   bbox numbers every run is the signature. Check `stdswitcher1` early when results
   refuse to change, but first prove the cache files exist on disk: identical results
   can also come from cause 8 below with zero cache files.

Diagnosis shortcut: build a minimal scratch control (box → concrete fracture →
`object_merge` of `CONSTRAINT_NETWORK` → attribcreate stamp → fresh
`rbdbulletsolver`, `useground=1`). If glue holds there, the wrapper is corrupt —
`copyTo` a fresh wrapper rather than debugging HDA internals (old wrappers can
reference deleted DOPs: `positionpath='../Position'` →
`Required attribute name is missing` cascading as `Invalid source`).

4. **The wrapper's `broken_constraints` SOP output is NOT broken-only.** It emits ALL
   constraints grouped by fracture level (`fracture1`, `fracture2`). Counting its
   prims proves nothing — judge glue by piece motion (output bbox across frames).
5. **Glue breaks IMPLICITLY** (impact vs strength) regardless of
   `enable_constraintbreaks=0`. Wrapper parms `glue_strength`/`glue_impulse_halflife`
   default to 1.0 — a dense tall stack snaps every joint by f2. Raise both
   (1000–1e6); `constraint_reloadfromsops` must stay 0.
6. **Lean past the critical angle topples however strong the glue**:
   crit = atan(half_width / (L/2)). A 0.6-wide × 5-tall column is 6.8°; 12–14° falls
   as a rigid body and no constraint knob saves it. Fix by geometry: widen the base
   (sizex 1.2 → crit 13.5°; verified motionless 70 frames at 12°), reduce the lean,
   or note that a ground plane above the piece base acts as a support bracket (a
   "floor through the middle of the pillar" is often that accidental footing). Set
   `useground=0` when a plane is wired into Collision Geometry, or Bullet's built-in
   y=0 plane double-collides mid-height.
7. `attribcreate::2.0` `type1` is a MENU index and on that node index 3 = **String**,
   not Float (labels shift per node — resolve via `parmTuple('type1').parmTemplate().menuLabels()`).
   A String `strength` is silently ignored by the Bullet glue solver; verify with
   `geo.findPrimAttrib(name).type()` after cooking. Prim-group expressions using
   `@P.y` on constraint LINE geometry match almost nothing (1/1070 prims) — height-
   graded glue by group expression is a dead end without VEX.
8. **Per-level `strength` stamps backfire:** an `attribcreate` Float `strength`
   covering ALL constraint prims (stamped by fracture-level group `fracture1`/`fracture2`)
   overrides wrapper `glue_strength` — then the value stops mattering: 100…10000
   gave byte-identical jigsaw-flush rubble. The attribute's *existence* flips the
   solver's force-comparison mode. Keep the single wrapper dial; delete stamp nodes
   to restore value response.
9. A tall leaning column reads as "glue too strong" when the final footprint ≈
   column length (it tips as one cracked monolith). Visible breakup needs strength
   roughly ≥10x lower than the tip-as-one-body value; verify by piece motion +
   y-histogram, not shaded screenshots (they under-sell separation).
10. **Recursive fracture = pre-cut hierarchy, not runtime re-cut:** raise
   `rbdconcretefracture::4.0` `fracturelevel` 2 → 3. Each level adds a constraint
   group (`fracture1/2/3`) plus finer fragment shells; the ground impact overcomes
   the finer joints and peels level-3 gravel out of level-1 chunks (verified: porous
   debris field, wide size variety, ejected small pieces). Joint count balloons:
   ~1.1k constraint lines at level 2 → ~6.5k at level 3. Tune burst violence with
   the single `glue_strength` dial; verify with bbox spread per frame + a mid-impact
   screenshot (shaded stills under-sell separation).
11. **The constraint branch must reference the pose node, never copy it.** When the
   constraint chain (matfrac `CONSTRAINT_NETWORK` → its own Transform → the solver's
   Constraint Geometry input) has an xform whose parms were hand-copied from the
   pieces' pose node (`lean1`), editing the pose desyncs constraint endpoints from
   the posed pieces — the glue reads as dead, frozen, or pre-stretched at f1. Fix:
   channel-reference every transform parm on the constraint-side xform
   (`parm.setExpression('ch("../lean1/rz")')`; the path inside `ch()` MUST be
   quoted — unquoted fails with "extra tokens detected in expression"). Then
   `resetsim` and verify: distance between pieces-geometry and constraint-geometry
   bbox centers should be <0.05 at rest.
12. **Scene cleanup is reachability + reference-scanning, never name-matching.** A
   fracture sandbox (`/obj/EX_RBD`) can coexist with the finished sim for many
   sessions. To delete safely: (a) walk upstream from the keeper's dopnet `sources`
   parm via `node.input(i)` (it may return a Node directly — unwrap with
   `isinstance(x, hou.Node)`) to get the live object set; (b) before deleting
   anything else, scan `hou.node('/').allSubChildren()` — for each non-keeper, every
   parm tuple: `parm.evalAsString()` containing another object's path proves a
   reference (`geo`/`soppath`/`objpath` parms), and `hou.hda.containsHDAInstance(n)`
   + `hou.hda.installedHDAs()` counts HDA copies (a bare `installedHDAs()` list is
   NOT instances — count 5 there while 0 instances existed); (c) an HDA wrapper's
   internal `sopref` parms pointing at deleted objects resolve to **None with no
   error** — cook the survivor and check output is unchanged before trusting it.
   Verify deletions with `hou.node(path) is None` and a per-frame output-bbox sweep
   identical to pre-delete. Houdini's built-in dead-reference cleanup
   (`hou.session.removeDanglingNodeReferences()`) may be absent from a trimmed
   scripting namespace — do the scan yourself. Always versioned-save-as before and
   after (v3 → v4), never overwrite.
13. **A per-frame check counts only if it measures the node that carries the sim.**
   A sweep printing identical prim counts and identical bbox at frames 1/50/100 is
   proof you read a pre-solver static SOP, not proof of a stable sim — a real collapse
   grows x/z spread and compresses y toward the ground plane, so print stats PER FRAME
   and demand that they change. After a fresh hip load, re-derive node paths in the
   same call (`o.allSubChildren()` + type/name filter): a node name carried from
   session memory returns None on disk (`rbdconfig` did not exist in the
   Bullet-Studios network — real names were `hs_rbd`, `matfrac`, `hs_glueprop`), and a
   None mid-script silently aborts the rest of the sweep, which then reads as a broken
   scene. Round-trip proof for any save claim, in one pass: save to an ABSOLUTE path →
   `ls`/md5 the real directory (relative saves follow the process HOME — a wrong
   directory looks like a corrupt file) → `hou.hipFile.load(path,
   suppress_save_prompt=True)` (`ignore_save_prompt` does not exist;
   `hou.hipFile.name()` is the current file) → press `resetsim` → frame sweep +
   read-back. Two saves of one session md5 differently by design (embedded
   timestamps) — never read that as corruption.
14. **A pieces-below-ground bbox is undiagnosed, not a verdict.** Before calling a
   fall-through a bug, read the ground/collision SOP's actual height and the dopnet's
   `collision_object` source: a piece pile resting at y≈-4 when the floor plane is at
   y≈-4 is correct physics, while collision parms pointing at a deleted/moved object
   is the real fault. Compare piece y-extent to the measured ground bbox — never to an
   assumed y=0.
