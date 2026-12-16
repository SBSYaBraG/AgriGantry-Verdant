const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function surface() {
  const listeners = new Map();
  return {
    addEventListener(type, fn) { listeners.set(type, fn); },
    fire(type, extra = {}) { listeners.get(type)?.({preventDefault() {}, ...extra}); }
  };
}

test("background route heartbeats answer incoming status without timers or held-arrow renewals", () => {
  const events = new Map(), sent = [];
  const socket = {connected: true, on(name, handler) { events.set(name, handler); },
    volatile: {emit(name, data) { sent.push([name, data.action]); }}};
  const source = readFileSync(path.join(__dirname, "../static/js/held-jog.js"), "utf8");
  vm.runInNewContext(source + "\nbindGardenRouteHeartbeat", {document: {hidden: true}})(socket);
  const status = panel => events.get("status_update")({panel});
  status({active: "trial"});
  status({active: "dry"});
  status({active: null, demo: {}});  // Between two routes in the same pass.
  status({active: null, demo: null});
  status({active: "jog"});
  socket.connected = false;
  status({active: "plant"});
  assert.deepEqual(sent, Array.from({length: 3}, () => ["panel_garden", "watch"]));
});

function panel() {
  const window = surface(), document = surface(), button = surface();
  Object.assign(button, {dataset: {axis: "z", sign: "-1"}, setAttribute() {}, setPointerCapture() {}});
  const context = {window, document, setInterval(fn) { context.renew = fn; }};
  const calls = [];
  const socket = {id: "tab", connected: true, on() {}, timeout() { return this; },
    emit(name, data, callback) { calls.push({...data, callback}); }};
  socket.volatile = socket;
  const bind = vm.runInNewContext(readFileSync(path.join(__dirname, "../static/js/held-jog.js"), "utf8") + "\nbindHeldJog", context);
  bind([button], socket, () => socket.connected && !document.hidden, () => {});
  const press = () => button.fire("pointerdown", {button: 0, isPrimary: true, pointerId: 1});
  const actions = () => calls.map(c => c.action);
  return {window, document, button, socket, calls, press, actions, renew: context.renew};
}

test("a late start acknowledgement after release cannot move the axis", () => {
  const p = panel();
  p.press();
  p.button.fire("pointerup", {pointerId: 1});
  p.calls[0].callback(null, {ok: true, press: "old"});
  p.renew();
  assert.deepEqual(p.actions(), ["jog_start", "jog_release"]);
});

test("held arrows renew only until release, pointer cancellation or focus loss", () => {
  for (const stop of [
    p => p.button.fire("pointerup", {pointerId: 1}),
    p => p.button.fire("lostpointercapture", {pointerId: 1}),
    p => p.button.fire("pointercancel", {pointerId: 1}),
    p => p.window.fire("blur"),
    p => p.window.fire("farmbot:page", {detail: "garden"}),
    p => { p.document.hidden = true; p.document.fire("visibilitychange"); }
  ]) {
    const p = panel();
    p.press();
    p.calls[0].callback(null, {ok: true, press: "current"});
    p.renew();
    stop(p);
    p.renew();
    assert.deepEqual(p.actions(), ["jog_start", "jog_keep", "jog_keep", "jog_release"]);
    assert.equal(p.calls.at(-1).press, "current");
  }
});

test("a disconnected keyboard press cannot resume in another socket session", () => {
  const p = panel();
  p.button.fire("keydown", {key: "Enter", repeat: false});
  p.button.fire("keydown", {key: "Enter", repeat: true});
  p.socket.id = "new tab";
  p.calls[0].callback(null, {ok: true, press: "old"});
  p.renew();
  assert.deepEqual(p.actions(), ["jog_start"]);
});
