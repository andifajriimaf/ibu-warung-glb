# ibu-warung-glb

Ibu Warung — a middle-aged Indonesian warung vendor in a daster and apron — as a
rigged, animated **GLB** for the KosKita Simulator (Three.js) game.

- Viewer: <https://andifajriimaf.github.io/ibu-warung-glb/>
- Download: <https://github.com/andifajriimaf/ibu-warung-glb/releases/download/v1/ibu-warung.glb>

Everything is built in GitHub Actions on an Ubuntu runner with headless Blender
4.2 LTS plus the [MPFB2](https://github.com/makehumancommunity/mpfb2)
(MakeHuman Community) extension, so nothing has to be installed locally.

## What is in the GLB

| | |
|---|---|
| Skeleton | MakeHuman `game_engine` rig, skinned, game-engine materials |
| Clips | `Idle` (96 frames, 4 s) and `Walk` (24 frames, 1 s) at 24 fps |
| Units | metres, feet on the ground plane, facing +Z after `export_yup` |
| Body | female, age ≈ 0.65, weight ≈ 0.55, muscle ≈ 0.40, height ≈ 0.40, asian, `middleage_asian_female` skin |
| Look | daster (`female_casualsuit02`) with a procedural batik texture, `shoes05` sandals, `ponytail01` hair, a cream apron modelled in the script |

## Files

| Path | What it is |
|---|---|
| `tools/build_character.py` | The Blender script that builds, animates and exports the character |
| `tools/validate_glb.py` | Parses the GLB and checks the clips are named exactly `Idle` and `Walk` |
| `.github/workflows/build.yml` | Build, validate, render, deploy Pages and publish the release |
| `index.html` | The three.js viewer (OrbitControls, Idle/Walk buttons, auto-spin) |
| `models/ibu-warung.glb` | On the deployed site, copied out of `dist/` |

## How to use it in KosKita

Put the file in `public/models/ibu-warung.glb`, then:

```js
quaterniusChars.createAsync({ customGlbUrl: './models/ibu-warung.glb', customGlbHeight: 1.58 });
```

`riggedNpc.ts` matches the clips with `/^idle/i` and `/walk/i`, so the two clip
names are exactly `Idle` and `Walk` and nothing else has to be wired up.

## Re-running the build

**Actions → Build Ibu Warung GLB → Run workflow** (a push to `main` does the same).
It takes roughly 10–20 minutes: a cold run downloads Blender (~250 MB) and the CC0
system assets (~267 MB), later runs restore both from `actions/cache`.

The run does this:

1. Restores Blender, the asset zip and the MPFB2 extension from cache, downloading
   only what is missing.
2. Runs `blender --background --factory-startup --python tools/build_character.py
   --python-exit-code 1`.
3. Validates the GLB: header, JSON chunk, both clip names, skin and `JOINTS_0`
   attributes, self-contained images, and a report of size, mesh/bone/mesh-object counts.
4. Renders three Cycles CPU previews (80 samples, grey stage, three area lights).
5. Publishes `index.html`, `models/ibu-warung.glb` and the previews to GitHub Pages.
6. Attaches the GLB and the previews to the `v1` release, for a stable download link.

### Tweaking the character

Everything lives at the top of `tools/build_character.py`:

- `MACRO_DETAILS` — gender, age, weight, muscle, height, race. `height` is a
  MakeHuman macro target (0–1), not metres: the script measures the built body and
  reports the real height in metres (`build-report.json`).
- `BASE_POSE`, `WALK_KEYS`, `WALK_PELVIS_Z`, `build_idle()` — the animation.
  Rotations are given in **world** axes and converted through each bone's rest matrix,
  because bone roll is whatever MPFB picked.
- `APRON_CHEST_FRACTION`, `APRON_HEM_FRACTION` — apron width as a fraction of body
  height. The apron is placed from the rig's own bone positions, so it stays on the
  chest whatever scale MPFB builds at.
- `_batik_color_node()` — the batik motif. It is baked to a 512 px texture because
  glTF carries images, not shader graphs.

Size control: textures are capped at 512 px by `limit_textures()` (nine PNGs at 1024 px
made the first build 8.25 MB), assets are added
at subdivision level 0 and the apron at level 1, so the GLB stays inside the 6 MB
budget. `build-report.json` records the final size, vertex and bone counts.

### Troubleshooting

- **MPFB2 not found** — the extension must sit in
  `~/.config/blender/4.2/extensions/user_default/mpfb` with its
  `blender_manifest.toml`, which gives the module name `bl_ext.user_default.mpfb`.
  If the module id in `blender_manifest.toml` ever changes, update `enable_mpfb()`
  in the script.
- **Asset missing** — every optional asset (eyes, brows, lashes, hair, clothes, shoes)
  logs `ASSET MISSING` and is skipped rather than failing the build, and the name is
  recorded in `build-report.json`. Only the skin is required.
- **Apron missing from the export** — the apron is parented to the armature, not the
  basemesh, because MPFB's export staging walks the armature's direct children. The
  script fails loudly if the apron does not reach the export copy.

## Licences

- **Blender** — GPL, downloaded from <https://download.blender.org/release/Blender4.2/>.
- **MPFB2** — GPL-3.0-or-later, <https://github.com/makehumancommunity/mpfb2>.
- **MakeHuman system assets** (`makehuman_system_assets_cc0.zip`) — **CC0**: body
  mesh, targets, rigs, weights, skin, eyes, brows, lashes, teeth, tongue, hair,
  clothes and shoes used here. <https://files.makehumancommunity.org/asset_packs/makehuman_system_assets/>
- **Apron geometry and the batik pattern** — generated by `tools/build_character.py`
  in this repository, no external textures, no licensed fabric scans.
- **three.js** — MIT, loaded from unpkg by `index.html`.
