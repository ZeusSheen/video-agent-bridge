# After Effects (`ae`)

Part of the ppro-bridge manual. Start at `SKILL.md` in the repository root (preconditions, failures and guards);
this file holds the detail for the `ae` command. Every op and read with its params: `manual/ae-reference.md`
(generated; search it for the op's heading, do not read it whole).

Measured on After Effects (Beta) 27.1 build 71, the first with the UXP API this needs; the live suite also passed on
27.2 build 14 (30 Dec 2026). After Effects has a plugin of its own (`plugin_ae/`) and shares the broker with Premiere; each app has its own queue. No ExtendScript, no `eval`.

## Before anything else

1. `python ppro.py ae ping`: the app's version and `project.file` (null: never saved). `NO_PANEL`: After Effects is not
   open or its plugin is not loaded. The bridge loads it when the setup window's "Connect After Effects too" switch is
   on (`python -m ppro_bridge.doctor --after-effects on`, with the user's OK, then the bridge has to be started
   again), or when it was started with `start_bridge_ae.bat`; it needs the UXP Developer Tool, as the Premiere panel does.
   The bridge starts that tool by itself and closes it again (measured on 27.1); it tries three times. If nothing loads,
   ask the user to open the tool and restart After Effects.
2. `python ppro.py ae inspect`: the project's items with their ids; `--params '{"comp": "Main"}'`: that comp's layers,
   top first. Address things by id from here on: names repeat and indexes move.
3. Write to a project the user works in only when they ask. `--project NAME` or `--project-prefix PAB_TEST` makes After
   Effects refuse when another project is open.

## Commands

| Command | Does |
|---|---|
| `ae query --what layer --params '{"layerId": 12}'` | One read: `comp`, `layer`, `text`, `properties`, `property`, `effects`, `masks`, `markers`, `render_queue`, `fonts`, `selection`, ... |
| `ae apply_ops --json ops.json --dry-run`, then without `--dry-run` | Writes, in one undo step, each read back |
| `ae frame --params '{"compId": 1, "atSeconds": 2, "outputPath": "<folder>/f.png"}'` | One frame as a PNG (a full path): look at it after a visible change |
| `ae open_project --params '{"path": "<folder>/x.aep"}' --confirm-caution`, `ae new_project --confirm-caution` | Open a project, or start an empty one. Refused while the open one has unsaved changes (it would be closed): ask the user, `save_project`, then again. Open only a project the user named |
| `ae save_project --confirm-caution` | Save; `--params '{"path": "..."}'` saves under a new name, and the new file is then the open project |
| `ae render --params '{"items": [3]}' --confirm-caution` | Start rendering (does not wait); `ae query --what render_status` follows it |
| `ae render_pause --params '{"pause": true}' --confirm-caution`, `ae render_stop --confirm-caution` | Pause the render under way (`{"pause": false}` goes on with it), or stop it |
| `ae purge --params '{"target": "IMAGE_CACHES"}' --confirm-caution` | Free memory; `UNDO_CACHES` and `ALL_CACHES` also empty Edit > Undo |

## `apply_ops`

```json
[{"op": "comp.create", "name": "Title", "width": 1080, "height": 1920, "durationSeconds": 5, "frameRate": 25, "as": "c"},
 {"op": "layer.add_null", "compRef": "c", "name": "Rig", "as": "rig"},
 {"op": "layer.add_text", "compRef": "c", "text": "Hello", "as": "t"},
 {"op": "layer.set_parent", "layerRef": "t", "parentRef": "rig"},
 {"op": "property.set_values_at_times", "layerRef": "t", "property": ["ADBE Transform Group", "ADBE Opacity"],
  "times": [0, 0.5], "values": [0, 100]}]
```

- Ops run in order inside one undo group; each sees the project as the ops before it left it, and is read back right
  after it runs (`results[i].readBack`, `verified`).
- Handles: `"as": "name"` on an op that makes a comp, a layer or an item, then `layerRef`, `compRef`, `itemRef`, ... in
  a later op of the same request in place of the id. `layer.split` hands back the second half, `layer.precompose` the
  new comp; `layer.precompose` takes `layerRefs`, a list. The reply's `handles` gives the ids for the next request.
- Properties are addressed by a path from the layer: matchNames (best: the same in every language), display names or
  1-based indexes. `ae query --what properties` lists them.
- `--dry-run` checks every op against the project as it is. An op on something an earlier op makes is marked
  `deferred`: it is checked when it runs.
- Caution ops (`project.set`, `property.set_expression`, `project.replace_font`, the project-wide clean-ups) need
  `--confirm-caution`: ask the user first. Over MCP, these and ops that remove something (not `property.remove_key`) run dry until `confirm: true`;
  the caution actions (`save_project`, `render`, ...) are refused until then.

## When something fails

- Refused before anything ran: the code says why (`BAD_PARAMS`, `NOT_FOUND`, `PRECONDITION_FAILED`) and the project is
  as it was.
- `TRANSACTION_FAILED` with outcome `partial`: the ops before `data.failedAt` did run. Their read-backs are in
  `data.results`; Edit > Undo takes them back in one step. Do not send the whole request again: undo first, or send
  only the ops that are missing.
- `VERIFY_FAILED`: everything ran, and at least one value reads back different. Read `data.results`.
- `WRITE_LIMIT`: the broker's runaway guard (300 writes a minute). Put more ops into one request. `ae render_stop` is
  never held back by it.
- No answer, and After Effects shows a dialog: the user has to answer it. The bridge cannot.

## Rendering

1. `rq.add` the comp, then on that item `om.apply_template`, `om.set_file`, `rq.set {"render": true}`, all in one request.
   Template names are in After Effects' language: take them from `ae query --what render_queue`.
2. `ae render` starts every QUEUED item, the user's too, so `items` must name exactly the QUEUED ones; leave one out
   with `rq.set {"render": false}`. It refuses an output file that exists.
3. Poll `ae query --what render_status`: `running`, then `done`, `stopped` or `failed`.
4. `ae render_stop` answers once After Effects has stopped, and leaves a partial file. The item ends USER_STOPPED, or
   goes back to QUEUED when it had only just started; then the next `ae render` includes it. A rendered or stopped item
   cannot be changed: `rq.duplicate` it.

5. Two queued items that write the same file are refused, and so is a file that exists. In a 32-bit project `ae frame` is too
   dark (its reply warns): judge brightness in a render.
6. Straight on to Premiere: `ae_place` does all of this and places the file (`manual/versions-and-delivery.md`).

### Straight alpha

The API cannot set an output module's "Color: Straight (Unmatted)". The templates with alpha that ship with 27.2 are
premultiplied (matted with black): "High Quality with Alpha" / "具有 Alpha 的高品质" is QuickTime ProRes 4444. Only a PNG-sequence
template was Straight. For soft glows and shadows over a bright picture ask the user once for a template: Edit > Templates >
Output Module > New, QuickTime, RGB + Alpha, Straight (Unmatted), a name such as "Straight alpha"; after that
`om.apply_template` and `ae_place --template "Straight alpha"` take it.

### In Media Encoder, so After Effects stays free

`ae render --params '{"items": [3], "mediaEncoder": "queue"}'` hands the items over instead (`"start"` also starts Media
Encoder's queue). Same preparation, same `items` rule; `render_status` says `in Media Encoder` once it has them (it takes
about 30 s to open). Measured on 27.2:

- It encodes with the preset Media Encoder used LAST, not with the output module's settings. An H.264 preset loses the
  alpha channel and changes the file's extension: for an overlay with transparency render in After Effects.
- `"start"` starts everything waiting there, the user's own jobs too: ask first, or use `"queue"`.
- A name that exists gets `_1`; nothing is overwritten. The bridge does not see when the file is done: look for the file,
  or read Media Encoder's log (`Documents/Adobe/Adobe Media Encoder (Beta)/<version>/AMEEncodingLog.txt`).
- It works from a copy of the project: a folder `<project>.aep_AME` appears beside it.
- It runs a second, invisible After Effects. If `ae ping` then shows `"file": null` while the user has a project open, the
  plugin answering may be the one in there: ask the user to close Media Encoder and start the bridge again.

## A word that grows bold (variable fonts)

`text.animate_axis` moves an axis of a variable font: weight (`wght`), width (`wdth`), slant (`slnt`), optical size (`opsz`).

```json
[{"op": "text.set", "layerId": 12, "props": {"font": "NotoSerifSC-ExtraLight"}},
 {"op": "text.animate_axis", "layerId": 12, "axis": "wght", "start": 4, "end": 6,
  "keys": [{"t": 0.5, "value": 200}, {"t": 1.1, "value": 900}], "name": "bold on the beat"}]
```

- `ae query --what fonts --params '{"variable": true}'` lists the fonts that can, with each axis' range. Chinese ones too
  (Noto Sans SC, Noto Serif SC, where installed). Any other font is refused.
- Only characters `start` up to (not including) `end` move; without them, all of the text. The rest keeps the font's look.
- A bolder word is wider: what follows it on the line shifts. Centre the line, or leave room.
- Keys are linear. Ease them with `property.set_key` on the path in `readBack.property`.

## A mask that is soft on one side (`feather`)

`mask.add` and `shape.set_path` take `feather`: points on the outline with a width each. `segment` 0 runs from the first
vertex to the second; `at` is 0 to 1 along it; `radius` in pixels, positive softens outwards, negative inwards.

- Give the sides that stay hard points of radius 0 near both ends, else the softness runs on round the corner.
- Outwards needs picture outside the mask: on a solid that ends at the mask's edge there is nothing to fade into.
- With `atSeconds` the feather is keyed together with the path.

## Measured behaviour worth knowing

- `ae frame` keeps the comp's transparency: white text over no background looks like a blank PNG on a white viewer.
- A line break in text reads back as `\r`.
- Making a key roving moves it in time at once (1 s became 1.084 s): read the keys again before using a time.
- `property.set_dropdown_items` replaces the Dropdown Menu Control with an effect of another matchName; find it again
  by name or index.
- Essential Graphics: `property.add_to_mogrt` and `comp.set_mogrt_control_name` build a template's controls. The user
  exports the .mogrt by hand: the API call for it made no file. Opening the panel is not offered: it once put up a
  modal error dialog.
- Playback is not offered: starting and stopping a preview over the API crashed After Effects 27.1 five
  times in 86 on a 12-layer comp. Look at frames (`ae frame`), or ask the user to press Space.
- When `project.file` reads empty on a project that was saved, After Effects is probably crashing: it puts up "you will
  have a chance to save your project" and quits once that is answered. Tell the user; do not go on working.

- Fonts: `ae query --what fonts --params '{"family": "Arial"}'` lists a family's styles with the PostScript names text needs.
- `comp.create` and `comp.set` round a duration to whole frames; the reply gives the real one.

Not offered: closing a project without opening another, quitting, menu commands by id, writing preferences, XMP writes, 3D
materials and parametric meshes (a 3D prop is rendered with three.js in the HTML renderer, with alpha, and imported).
`tests/live/ae_coverage.json` gives the reason for each API member left out.
