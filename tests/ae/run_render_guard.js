/* ae.render's refusal of two QUEUED items on one output path, and ae.render_stop's resume items, on a mock render queue,
 * for tests/test_ae_plugin.py. One JSON object. */
const spec = require("../../plugin_ae/lib/spec.js");
const core = require("../../plugin_ae/lib/core.js")({ ppro: null, spec, log: () => {} });

/* A render queue over the list `items` (1-based through item(i)); calls counts renderAsync. onStop runs when stopped. */
function makeQueue(items) {
  const rq = {
    rendering: false, lastError: "", calls: 0, onStop: null,
    get numItems() { return items.length; },
    item(i) { return items[i - 1]; },
    renderAsync() { this.calls += 1; this.rendering = true; return {}; },
    stopRendering() { this.rendering = false; if (this.onStop) this.onStop(items); },
  };
  return rq;
}

function makeItem(comp, id, file) {
  return { status: "QUEUED", render: true, comp: { id, name: comp }, numOutputModules: 1, outputModule: () => ({ file }) };
}

function moduleFor(rq) {
  const shared = { project: () => ({ renderQueue: rq }), tryRead: (f) => { try { return f(); } catch (e) { return undefined; } },
    enumName: (_e, v) => v, entryKind: async () => null };
  return require("../../plugin_ae/lib/ops_render.js")({ ae: {}, core }, shared);
}

async function outcome(fn) {
  try { return { ok: true, data: await fn() }; } catch (e) { return { ok: false, code: core.codeOf(e), error: core.errorMessage(e) }; }
}

(async () => {
  const out = {};

  // 6. two QUEUED items writing one path (the case differs and the slashes too): refused before anything starts
  let items = [makeItem("A", 1, "C:" + "\\Out\\clip.mp4"), makeItem("B", 2, "c:" + "/out/CLIP.mp4")];
  let rq = makeQueue(items);
  let m = moduleFor(rq);
  out.samePath = Object.assign(await outcome(() => m.actions["ae.render"]({ items: [1, 2] })), { calls: rq.calls });

  // ... and distinct paths start
  items = [makeItem("A", 1, "/out/a.mp4"), makeItem("B", 2, "/out/b.mp4")];
  rq = makeQueue(items);
  m = moduleFor(rq);
  out.distinctPaths = Object.assign(await outcome(() => m.actions["ae.render"]({ items: [1, 2] })), { calls: rq.calls });

  // 7. a stop adds a QUEUED item of comp A (the one under way) and one of comp B: only A's is set aside
  items = [makeItem("A", 1, "/out/a1.mp4")];
  rq = makeQueue(items);
  m = moduleFor(rq);
  await m.actions["ae.render"]({ items: [1] });
  rq.onStop = (list) => {
    list[0].status = "USER_STOPPED";
    list.push(makeItem("A", 1, "/out/a2.mp4"));
    list.push(makeItem("B", 2, "/out/b1.mp4"));
  };
  const stopped = await m.actions["ae.render_stop"]();
  out.stop = { stopped: stopped.stopped, resumeItems: stopped.resumeItems,
    renderFlags: [2, 3].map((i) => rq.item(i).render), statuses: [1, 2, 3].map((i) => rq.item(i).status) };

  // the next ae.render names only the item still to render (item 3, comp B): the set-aside item is not counted
  out.nextRender = Object.assign(await outcome(() => m.actions["ae.render"]({ items: [3] })), { calls: rq.calls });
  console.log(JSON.stringify(out));
})();
