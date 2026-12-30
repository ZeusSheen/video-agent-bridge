/* Three read-back rules of the After Effects plugin, in node, for tests/test_ae_plugin.py:
 *   - comp.create on a comp whose duration After Effects rounds to whole frames (59.94 fps) verifies;
 *   - property.set_key verifies only the key sides the caller asked for; another side that changed is reported;
 *   - a frame saved from a 32 bits-per-channel project carries a warning.
 * Usage: node run_fixes.js <scratch folder>  -> one JSON object. */
const fs = require("fs");
const path = require("path");
const dir = process.argv[2];
const spec = require("../../plugin_ae/lib/spec.js");
const core = require("../../plugin_ae/lib/core.js")({ ppro: null, spec, log: () => {} });
const mockAe = require("./mock_ae.js");
const fsp = { lstat: async (p) => fs.lstatSync(p) };

function handlersFor(knobs) {
  const mock = mockAe(knobs, (p) => fs.writeFileSync(p, "png"));
  const h = require("../../plugin_ae/lib/handlers_ae.js")({ ae: mock.ae, core, fs: fsp, version: spec.version,
    pluginId: "org.pproagentbridge.ae", actions: Object.keys(spec.actions) });
  return { mock, h };
}
const ctx = { sideEffect() {} };

async function main() {
  const out = {};

  // 1. comp.create at 59.94 fps: the duration is rounded to whole frames (5 s -> 300 frames = 5.005 s)
  const whole = handlersFor({ wholeFrames: true });
  out.compCreate = await whole.h["ae.apply_ops"]({ ops: [{ op: "comp.create", name: "Whole", width: 1080, height: 1920,
    durationSeconds: 5, frameRate: 59.94 }] }, ctx);

  // 5. a frame of a 32-bit project, and of an 8-bit one
  const deep = handlersFor({ bitsPerChannel: 32 });
  deep.mock.items.push(deep.mock.makeComp("Deep", 100, 100, 1, 2, 25));
  out.frame32 = await deep.h["ae.frame"]({ comp: "Deep", atSeconds: 1, outputPath: path.join(dir, "deep.png") }, ctx);
  const flat = handlersFor({});
  flat.mock.items.push(flat.mock.makeComp("Flat", 100, 100, 1, 2, 25));
  out.frame8 = await flat.h["ae.frame"]({ comp: "Flat", atSeconds: 1, outputPath: path.join(dir, "flat.png") }, ctx);

  // 2. property.set_key on one side of a key, on a fake property (one ease per side, interpolation numbers as AE's)
  out.setKey = setKeyCases();
  out.projects = await projectCases();
  console.log(JSON.stringify(out));
}

// 6. ae.open_project / ae.new_project: never over unsaved changes, and the project that is open afterwards is read back
async function projectCases() {
  const file = path.join(dir, "Other.aep");
  fs.writeFileSync(file, "aep");
  const run = async (action, params, dirty, quirk) => {
    const { mock, h } = handlersFor({});
    const app = mock.ae.app, calls = [];
    const open = { file: path.join(dir, "Mine.aep"), dirty, numItems: 3, renderQueue: { rendering: false } };
    Object.defineProperty(app, "project", { configurable: true, get: () => open });
    app.openFast = (p) => { calls.push("open"); if (quirk !== "ignored") open.file = p; };
    app.newProject = () => { calls.push("new"); open.file = null; open.numItems = 0; };
    try { return { calls, data: await h[action](params, ctx) }; } catch (e) { return { calls, code: e.code }; }
  };
  return { clean: await run("ae.open_project", { path: file }, false), dirty: await run("ae.open_project", { path: file }, true),
    missing: await run("ae.open_project", { path: path.join(dir, "no.aep") }, false),
    ignored: await run("ae.open_project", { path: file }, false, "ignored"),
    fresh: await run("ae.new_project", {}, false), freshDirty: await run("ae.new_project", {}, true) };
}

function setKeyCases() {
  const ae = { KeyframeInterpolationType: { LINEAR: 1, BEZIER: 2, HOLD: 3 }, PropertyValueType: { OneD: 1, TwoD: 2 },
    KeyframeEase: function KeyframeEase(speed, influence) { this.speed = speed; this.influence = influence; } };
  const tryRead = (f) => { try { return f(); } catch (e) { return null; } };
  const comp = { frameDuration: 1 / 30, name: "C" };
  const LIN = 1, BEZ = 2, HOLD = 3;
  // quirk: "none" | "inFollowsOut" (AE sets the in side to LINEAR when the out side is BEZIER) | "outIgnored"
  let quirk = "none";
  function makeLayer() {
    const keys = [{ time: 0, value: 0.5, inType: HOLD, outType: HOLD, inEase: [{ speed: 0, influence: 33.33 }],
      outEase: [{ speed: 0, influence: 33.33 }] }];
    const prop = {
      matchName: "ADBE Test", propertyValueType: 1, isSpatial: false, canVaryOverTime: true,
      setValue() {},
      get numKeys() { return keys.length; },
      keyTime: (k) => keys[k - 1].time, keyValue: (k) => keys[k - 1].value,
      keyInInterpolationType: (k) => keys[k - 1].inType, keyOutInterpolationType: (k) => keys[k - 1].outType,
      keyInTemporalEase: (k) => keys[k - 1].inEase, keyOutTemporalEase: (k) => keys[k - 1].outEase,
      isInterpolationTypeValid: () => true,
      setInterpolationTypeAtKey(k, inV, outV) {
        const K = keys[k - 1];
        if (quirk !== "outIgnored") K.outType = outV;
        K.inType = quirk === "inFollowsOut" && outV === BEZ ? LIN : inV;
      },
      setTemporalEaseAtKey(k, inList, outList) { keys[k - 1].inEase = inList; keys[k - 1].outEase = outList; },
    };
    return { property: (s) => (s === "ADBE Test" ? prop : null) };
  }
  let layer = null;  // a fresh key for every case
  const shared = { project: () => ({}), tryRead, r6: (x) => (typeof x === "number" ? Math.round(x * 1e6) / 1e6 : x),
    findLayer: () => ({ layer, id: 7, name: "L", comp }), layerView: () => ({}) };
  const made = require("../../plugin_ae/lib/ops_properties.js")({ ae, core }, shared);
  const setKey = (op, q) => {
    quirk = q || "none";
    layer = makeLayer();
    const plan = made.ops["property.set_key"](null, Object.assign({ layerId: 7, property: ["ADBE Test"], atSeconds: 0 }, op),
      null, "ops[0] property.set_key");
    const rb = plan.readBack(plan.run());
    return { verified: rb.verified, key: rb.readBack.key, alsoChanged: rb.readBack.alsoChanged || null };
  };
  return {
    // outType only: AE also turns the in side to LINEAR; only the out side is verified
    outTypeOnly: setKey({ outType: "BEZIER" }, "inFollowsOut"),
    // inType only, nothing else changes
    inTypeOnly: setKey({ inType: "LINEAR" }, "none"),
    // outType asked, but AE leaves it: still not verified
    outTypeRefused: setKey({ outType: "BEZIER" }, "outIgnored"),
    // outEase only: the in ease is written as well (as before), so it is reported
    outEaseOnly: setKey({ outEase: [{ speed: 5, influence: 16 }] }, "none"),
  };
}

main();
