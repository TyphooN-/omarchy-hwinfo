"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const model = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, "../Model.js"), "utf8"), model);

function data(value, options = {}) {
  return { version: 1, truncated: false, groups: [{ id: "group-a", label: "Board", detail: "mock", sensors: [
    { id: "watts", label: "Driver power", kind: "power", value, method: "reading", source: "hwmon/power1_input",
      status: value === null ? "denied" : "", ...options },
  ] }] };
}

const empty = Object.create(null);
const plain = (obj) => JSON.parse(JSON.stringify(obj));

test("missing power and inventory have source-specific explanations", () => {
  const strings = JSON.parse(fs.readFileSync(path.join(__dirname, "../i18n/en.json"), "utf8"));
  for (const [status, source, method, key] of [
    ["unavailable", "nvidia-smi/power.draw", "reading", "nvidia_draw"],
    ["unavailable", "PCI 0000:0a:00.0", "reading", "no_gpu_sensors"],
    ["unavailable", "hwmon / thermal", "reading", "no_board_sensors"],
    ["unavailable", "GPU × 1", "sum", "incomplete_gpu"],
    ["sleeping", "PCI 0000:0a:00.0", "reading", "sleeping"],
    ["sampler_unavailable", "omarchy-hwinfo-rapl", "rapl_service", "sampler_unavailable"],
  ]) {
    assert.equal(model.statusKey(status, source, method), key);
    assert.ok(strings["status." + key]);
  }
});

test("validate protocol, duplicate IDs and unknown channel types", () => {
  assert.equal(model.snapshot("{"), null);
  assert.equal(model.snapshot(" ".repeat(1048577)), null);
  assert.equal(model.snapshot(JSON.stringify(data(2, { kind: "__proto__" }))), null);
  const invalid = data(2);
  invalid.groups.push(invalid.groups[0]);
  assert.equal(model.snapshot(JSON.stringify(invalid)), null);
  assert.equal(model.snapshot(JSON.stringify(data("0"))), null);
  assert.deepEqual(plain(model.snapshot(JSON.stringify(data(0)))), data(0));
});

test("a detected GPU stays visible without labeling its absence as zero watts", () => {
  const d = data(null, { kind: "availability", status: "unavailable", label: "GPU telemetry", source: "PCI" });
  d.groups[0].kind = "gpu";
  const snapshot = model.snapshot(JSON.stringify(d));
  assert.ok(snapshot);
  for (const view of ["electrical", "all", "graphics"]) {
    const row = model.table(snapshot, empty, empty, view, false)[1];
    assert.deepEqual([row.unit, row.status, row.hasCurrent], ["", "unavailable", false]);
  }
  assert.equal(model.table(snapshot, empty, empty, "temperature", false).length, 0);
  d.groups[0].sensors[0].value = 0;
  assert.equal(model.snapshot(JSON.stringify(d)), null);
});

test("only real samples participate in session statistics; zero counts", () => {
  let stats = empty;
  for (const [i, value] of [4, null, 0, 8].entries()) stats = model.sampleStats(data(value), stats, i);
  const r = model.table(data(null), stats, empty, "electrical", false)[1];
  assert.deepEqual([r.hasCurrent, r.status, r.lo, r.hi, r.mean], [false, "denied", 0, 8, 4]);
  const reset = model.table(data(8), model.sampleStats(data(8), empty, 4), empty, "electrical", false)[1];
  assert.deepEqual([reset.lo, reset.hi, reset.mean], [8, 8, 8]);
});

test("a changed source restarts statistics, and limits and contracts are not tracked", () => {
  const first = model.sampleStats(data(100), empty, 1);
  const changed = data(5, { method: "estimated", source: "vin × iin" });
  assert.equal(model.table(changed, model.sampleStats(changed, first, 2), empty, "electrical", false)[1].mean, 5);
  for (const method of ["limit", "contract"]) {
    const d = data(100, { method });
    assert.equal(model.table(d, model.sampleStats(d, empty, 1), empty, "electrical", false)[1].hasStats, false);
  }
});

test("only new RAPL service averages count and zero is a measurement", () => {
  const service = (value, sampleMs) => model.snapshot(JSON.stringify(data(value, {
    method: "rapl_service", source: "omarchy-hwinfo-rapl", sampleMs,
    status: value === null ? "sampler_unavailable" : "",
  })));
  const first = service(0, 5000);
  assert.ok(first);
  let stats = model.sampleStats(first, empty, 1);
  stats = model.sampleStats(first, stats, 2);
  const latest = service(30, 10000);
  stats = model.sampleStats(latest, stats, 3);
  stats = model.sampleStats(service(null), stats, 4);
  stats = model.sampleStats(latest, stats, 5);
  const row = model.table(latest, stats, empty, "electrical", false)[1];
  assert.deepEqual([row.reading, row.lo, row.hi, row.mean, row.places], [30, 0, 30, 15, 1]);
  for (const [value, stamp] of [[1, undefined], [1.51, 5000], [-0.1, 5000], [10000.1, 5000], [1, -1], [null, 5000]]) {
    assert.equal(service(value, stamp), null);
  }
});

test("base and ring clocks count each service sample once and only the base clock has decimals", () => {
  const clock = (value, sampleMs, extra = {}) => model.snapshot(JSON.stringify(data(value, {
    kind: "cpu_clock", method: "bus_clock", source: "TSC ÷ 22", sampleMs,
    status: value === null ? "sampler_unavailable" : "", ...extra,
  })));
  const first = clock(104, 5000), next = clock(104.125, 10000);
  assert.ok(first && next);
  let stats = model.sampleStats(first, empty, 1);
  for (const [tick, d] of [[2, first], [3, next], [4, next], [5, clock(null)]]) stats = model.sampleStats(d, stats, tick);
  for (const view of ["electrical", "all"]) {
    const r = model.table(next, stats, empty, view, false)[1];
    assert.deepEqual([r.reading, r.lo, r.hi, r.mean, r.places, r.unit], [104.125, 104, 104.125, 104.0625, 2, "MHz"]);
  }
  assert.equal(model.table(next, stats, empty, "temperature", false).length, 0);
  const ring = { method: "ring_clock", source: "intel_uncore_frequency/package_00_die_00 × base clock" };
  assert.equal(model.table(clock(2810.53, 5000, ring), empty, empty, "electrical", false)[1].places, 0);
  assert.ok(clock(2700, undefined, ring), "a direct reading has no service time");
  for (const [value, stamp, extra] of [[104, -1], [104, 1.5], [104, "5000"], [null, 5000], [0, 5000],
                                       [104, 5000, { kind: "power" }], [104, 5000, { method: "reading" }]]) {
    assert.equal(clock(value, stamp, extra), null, JSON.stringify([value, stamp, extra]));
  }
});

test("RAPL tenths reach every power column in both sensor views", () => {
  const sample = value => model.snapshot(JSON.stringify(data(value, { method: "rapl_service", sampleMs: 5000 })));
  const latest = sample(30.4);
  assert.ok(latest);
  const first = data(0, { method: "rapl_service", sampleMs: 1000 });
  const stats = model.sampleStats(latest, model.sampleStats(first, empty, 1), 2);
  for (const view of ["electrical", "all"]) {
    const r = model.table(latest, stats, empty, view, false)[1];
    assert.deepEqual([r.reading, r.lo, r.hi, r.mean].map(v => v.toFixed(r.places)), ["30.4", "0.0", "30.4", "15.2"]);
  }
});

test("power totals validate and track the history of each combined sample", () => {
  for (const method of ["sum", "package_gpu"]) {
    const parse = (value, kind = "power") => model.snapshot(JSON.stringify(data(value, { method, kind })));
    const first = parse(60.5), next = parse(60.1);
    assert.ok(first && next);
    assert.equal(parse(1, "limit"), null);
    assert.equal(parse(-1), null);
    const stats = model.sampleStats(next, model.sampleStats(first, empty, 1), 2);
    const r = model.table(next, stats, empty, "electrical", false)[1];
    assert.deepEqual([r.reading, r.lo, r.hi, r.mean].map(v => v.toFixed(r.places)), ["60.1", "60.1", "60.5", "60.3"]);
    assert.equal(model.table(next, stats, empty, "temperature", false).length, 0);
  }
});

test("a present but unreadable sensor keeps its history through a long gap", () => {
  let stats = model.sampleStats(data(5), empty, 1);
  for (let tick = 2; tick < 50; ++tick) stats = model.sampleStats(data(null), stats, tick);
  const stopped = model.table(data(null), stats, empty, "electrical", false)[1];
  assert.deepEqual([stopped.hasCurrent, stopped.hasStats, stopped.mean], [false, true, 5]);
  const recovered = model.table(data(15), model.sampleStats(data(15), stats, 50), empty, "electrical", false)[1];
  assert.deepEqual([recovered.lo, recovered.hi, recovered.mean], [5, 15, 10]);
});

test("collapsed groups, electrical filtering and stale-current presentation", () => {
  const mixed = data(0);
  mixed.groups[0].sensors.push({ ...mixed.groups[0].sensors[0], id: "temp", kind: "temperature", value: 36 });
  const stats = model.sampleStats(mixed, empty, 1);
  assert.equal(model.table(mixed, stats, empty, "electrical", false).length, 2);
  assert.equal(model.table(mixed, stats, { "group-a": true }, "all", false).length, 1);
  const stale = model.table(mixed, stats, empty, "all", true);
  assert.equal(stale.length, 3);
  assert.equal(stale[1].hasStats, true);
  assert.equal(stale[1].hasCurrent, false);
});

test("temperature view shows only thermal rows and preserves their session statistics", () => {
  const mixed = data(24);
  const power = mixed.groups[0].sensors[0];
  const thermal = { ...power, id: "temp1_input", label: "CPU package", kind: "temperature",
                    source: "coretemp/temp1_input", value: 36 };
  mixed.groups[0].sensors.push(thermal, { ...power, id: "fan1_input", label: "CPU fan", kind: "fan", value: 900 });
  mixed.groups.push({ id: "gpu", label: "GPU", detail: "amdgpu", sensors: [{ ...power, label: "GPU power" }] });
  mixed.groups.push({ id: "ssd", label: "SSD", detail: "nvme", sensors: [{ ...thermal, label: "Composite", value: 40 }] });
  let stats = model.sampleStats(mixed, empty, 1);
  thermal.value = 42;
  stats = model.sampleStats(mixed, stats, 2);
  const view = (mode) => model.table(mixed, stats, empty, mode, false);
  const temperature = view("temperature");
  assert.deepEqual(plain(temperature.map(r => r.title)), ["Board", "CPU package", "SSD", "Composite"]);
  assert.deepEqual(plain(view("electrical").map(r => r.title)), ["Board", "Driver power", "GPU", "GPU power"]);
  assert.deepEqual(plain(view("all").map(r => r.title)),
                   ["Board", "Driver power", "CPU package", "CPU fan", "GPU", "GPU power", "SSD", "Composite"]);
  const row = temperature[1];
  assert.deepEqual([row.unit, row.places, row.reading, row.lo, row.hi, row.mean], ["°C", 1, 42, 36, 42, 39]);
  assert.equal(model.table(data(24), stats, empty, "temperature", false).length, 0);
});

test("CPU frequency shares the matching All row and has statistics in Electrical", () => {
  const mixed = data(24);
  const group = mixed.groups[0];
  group.kind = "cpu";
  const base = group.sensors[0];
  const core = { ...base, id: "temp2_input", label: "Core 8", kind: "temperature", value: 42 };
  const clock = { ...base, id: "cpufreq:0:0:8", label: "Core 8 frequency", kind: "cpu_clock", value: 3456,
                  source: "cpufreq/policy0/scaling_cur_freq", method: "scaling_clock", coreTempId: core.id,
                  sharedPolicy: true };
  const unpaired = { ...clock, id: "cpufreq:0:0:9", label: "Core 9 frequency", coreTempId: "not-in-this-group" };
  const otherClock = { ...base, id: "freq1_input", label: "GPU clock", kind: "clock", value: 875 };
  group.sensors.push(core, clock, unpaired);
  mixed.groups.push({ id: "other", kind: "gpu", label: "GPU", detail: "mock", sensors: [otherClock] });

  assert.ok(model.snapshot(JSON.stringify(mixed)));
  let stats = model.sampleStats(mixed, empty, 1);
  clock.value = 3567;
  stats = model.sampleStats(mixed, stats, 2);
  const view = (mode, stale = false) => model.table(mixed, stats, empty, mode, stale);
  const all = view("all");
  assert.deepEqual(plain(all.map(r => r.title)), ["Board", "Driver power", "Core 8", "Core 9 frequency", "GPU", "GPU clock"]);
  assert.deepEqual([all[2].reading, all[2].unit, all[2].hasPairedClock, all[2].pairedMHz], [42, "°C", true, 3567]);
  assert.deepEqual([all[2].clockMethod, all[2].clockSource, all[2].sharedClock], [clock.method, clock.source, true]);
  assert.deepEqual(plain(view("cpu")), plain(all.slice(0, 4)));
  assert.equal(view("cpu", true)[2].pairedMHz, -1);
  assert.equal(view("all", true)[2].pairedMHz, -1);
  clock.value = null;
  assert.equal(view("all")[2].pairedMHz, -1);
  clock.value = 3567;

  const electrical = view("electrical");
  assert.deepEqual(plain(electrical.map(r => r.title)), ["Board", "Driver power", "Core 8 frequency", "Core 9 frequency"]);
  assert.deepEqual([electrical[2].unit, electrical[2].reading, electrical[2].lo, electrical[2].hi], ["MHz", 3567, 3456, 3567]);
  assert.equal(electrical[2].sharedClock, true);
  const temperature = view("temperature");
  assert.deepEqual(plain(temperature.map(r => r.title)), ["Board", "Core 8"]);
  assert.equal(temperature[1].hasPairedClock, false);
  assert.equal(temperature[1].sharedClock, false);
});

test("a malformed shared policy is rejected and changing scope resets clock statistics", () => {
  const wire = (d) => model.snapshot(JSON.stringify(d));
  assert.equal(wire(data(3000, { kind: "cpu_clock", sharedPolicy: "yes" })), null);
  assert.equal(wire(data(25, { kind: "temperature", sharedPolicy: true })), null);
  const one = wire(data(3000, { kind: "cpu_clock", method: "scaling_clock", sharedPolicy: false }));
  const shared = wire(data(2400, { kind: "cpu_clock", method: "scaling_clock", sharedPolicy: true }));
  const stats = model.sampleStats(shared, model.sampleStats(one, empty, 1), 2);
  const clock = model.table(shared, stats, empty, "electrical", false)[1];
  assert.deepEqual([clock.reading, clock.lo, clock.hi, clock.mean], [2400, 2400, 2400, 2400]);
});

test("board estimates carry validated raw millivolts and their multiplier", () => {
  const row = { kind: "voltage", label: "VCCIN", method: "hwinfo_profile", source: "nct6792/in0_input",
                rawMv: 1216, scale: 2 };
  const snapshot = (value, extra = {}) => model.snapshot(JSON.stringify(data(value, { ...row, ...extra })));
  const ok = snapshot(2.432);
  assert.ok(ok);
  const r = model.table(ok, empty, empty, "electrical", false)[1];
  assert.deepEqual([r.reading, r.rawMv, r.profileScale, r.detail], [2.432, 1216, 2, "nct6792/in0_input"]);
  assert.equal(model.table(ok, empty, empty, "electrical", true)[1].hasCurrent, false);
  assert.ok(snapshot(null, { rawMv: null }));
  assert.ok(snapshot(0, { rawMv: 0 }));
  for (const [value, extra] of [[2.4, {}], [2.432, { rawMv: "1216" }], [2.432, { scale: 3 }],
                                [null, {}], [2.432, { rawMv: null }], [2.432, {kind: "power"}],
                                [-2.432, { rawMv: -1216 }]]) {
    assert.equal(snapshot(value, extra), null);
  }
});

test("raw input updates do not reset estimates but a scale change does", () => {
  const fields = { kind: "voltage", label: "VCCIN", method: "hwinfo_profile", source: "nct6792/in0_input",
                   scale: 2 };
  const snapshot = (value, rawMv, scale = 2) => data(value, { ...fields, rawMv, scale });
  let stats = model.sampleStats(snapshot(2.4, 1200), empty, 1);
  const next = snapshot(2.8, 1400);
  stats = model.sampleStats(next, stats, 2);
  const r = model.table(next, stats, empty, "electrical", false)[1];
  assert.deepEqual([r.lo, r.hi], [2.4, 2.8]);
  const rescaled = snapshot(1.4, 1400, 1);
  const fresh = model.table(rescaled, model.sampleStats(rescaled, stats, 3), empty, "electrical", false)[1];
  assert.deepEqual([fresh.lo, fresh.hi], [1.4, 1.4]);
});

test("updates data in place without removing identical rows", () => {
  const values = [];
  const edits = [];
  const list = {
    get count() { return values.length; },
    get: (i) => values[i],
    append: (r) => { edits.push("append"); values.push({ ...r }); },
    insert: (i, r) => { edits.push("insert"); values.splice(i, 0, { ...r }); },
    remove: (i, n) => { edits.push("remove"); values.splice(i, n); },
    move: (i, j) => { edits.push("move"); values.splice(j, 0, values.splice(i, 1)[0]); },
    setProperty: (i, k, v) => { edits.push(k); values[i][k] = v; },
  };
  const tab = (v) => model.table(data(v), empty, empty, "electrical", false);
  model.sync(list, tab(2));
  const row = list.get(1);
  edits.length = 0;
  model.sync(list, tab(3));
  assert.equal(list.get(1), row);
  assert.deepEqual(edits, ["reading"]);
});

test("keeps markup-shaped labels only as data and renders owned hardware text as plain text", () => {
  const payload = '<img src="https://example.invalid/tracker">';
  const d = data(1, { label: payload });
  assert.equal(model.table(model.snapshot(JSON.stringify(d)), empty, empty, "all", false)[1].title, payload);
  const qml = fs.readFileSync(path.join(__dirname, "../SensorPanel.qml"), "utf8");
  assert.match(qml, /component Label: Text\s*\{\s*textFormat: Text\.PlainText/);
  assert.equal((qml.match(/\bText\s*\{/g) || []).length, 1);
  assert.doesNotMatch(qml, /tooltipText:.*(?:title|detail|source|entry\.)/);
});

const dimm = { slot: "DIMM_A1", bank: "NODE 1", sizeMiB: 16384, type: "DDR4", form: "DIMM", ranks: 2,
               maxMts: 3466, configuredMts: 2495, configuredMv: null, manufacturer: "G.Skill",
               manufacturerSource: "part_number", part: "F4-3600C16-16GTZNC" };
const eeprom = { address: "3-0050", type: "DDR4", manufacturer: "Micron", part: "EX-3200-SPD",
                 profiles: [{ kind: "xmp", number: 1, rate: 3200, cycles: [16, 18, 18, 36], mv: 1350 },
                            { kind: "jedec", number: 0, rate: 3200, cycles: [22, 22, 22, 52], mv: 1200 }] };
const inventory = (memory, version = 1) => JSON.stringify({ version, memory });
const names = ["CL", "tRCD", "tRP", "tRAS", "CR", "tCWL", "tRFC", "tREFI", "tWR", "tRTP", "tWTR", "tWTR_L", "tRRD",
               "tRRD_L", "tFAW", "tCCD_L", "tCCD_WR_L", "tRDRDDR", "tRDRDDD", "tWRWRDR", "tWRWRDD", "tWRRDDR",
               "tRDWRSR", "tRDWRDR", "tRDWRDD", "tCKE", "tXP", "tXPDLL", "tPRPDEN", "tMOD", "tMRD", "tZQoper",
               "tZQCS", "tXSDLL"];
const active = { channels: ["A", "B", "C", "D"], timings: Object.fromEntries(names.map((name, i) => [name, i + 10])),
                 chips: { tWR: 20, tRTP: 10 }, below: { tFAW: 27 } };
const controller = { status: "", undecoded: 0, sets: [active], grade: 2400, scrambling: true };
const noController = { status: "unsupported", undecoded: 0, sets: [], grade: null, scrambling: null };

test("memory details are validated strictly and never carry unexpected fields", () => {
  const good = { firmware: true, modules: [dimm, { ...dimm, slot: "DIMM_B1", configuredMv: 1350,
                 manufacturer: "", manufacturerSource: "", ranks: null }], spd: [eeprom], spdUnreadable: 1,
                 controller };
  assert.deepEqual(plain(model.memory(inventory(good))), good);
  const profile = eeprom.profiles[0];
  for (const bad of [
    { ...good, modules: [{ ...dimm, sizeMiB: 0 }] },
    { ...good, modules: [{ ...dimm, manufacturerSource: "guess" }] },
    { ...good, modules: [{ ...dimm, manufacturer: "", manufacturerSource: "firmware" }] },
    { ...good, modules: [{ ...dimm, manufacturer: "G.Skill", manufacturerSource: "" }] },
    { ...good, modules: [{ ...dimm, configuredMv: 3 }] },
    { ...good, modules: [{ ...dimm, serial: "SERIAL" }] },
    { ...good, modules: new Array(65).fill(dimm) },
    { ...good, spd: [{ ...eeprom, address: "../x" }] },
    { ...good, spd: [{ ...eeprom, profiles: [{ ...profile, cycles: [16, 18, 18] }] }] },
    { ...good, spd: [{ ...eeprom, profiles: [{ ...profile, kind: "expo" }] }] },
    { ...good, spdUnreadable: -1 },
    { ...good, extra: true },
  ]) assert.equal(model.memory(inventory(bad)), null, JSON.stringify(bad).slice(0, 160));
  assert.equal(model.memory("{"), null);
  assert.equal(model.memory(inventory(good, 2)), null);
});

test("clock methods and controller states have display captions", () => {
  const en = require("../i18n/en.json");
  for (const key of [...model.methods.map(m => "methods." + m), "controller.unsupported",
                     "controller.sampler_unavailable", "controller.undecoded"]) {
    assert.ok(en[key]?.trim(), key);
  }
  assert.doesNotMatch(en["status.sampler_unavailable"], /package power/i);
});

test("active timings are validated strictly", () => {
  const parse = c => model.memory(inventory({ firmware: false, modules: [], spd: [], spdUnreadable: 0, controller: c }));
  const set = extra => ({ ...controller, sets: [{ ...active, ...extra }] });
  for (const good of [controller, noController, { ...noController, status: "sampler_unavailable" },
                      { ...noController, status: "undecoded", undecoded: 4 }, { ...controller, scrambling: false },
                      { ...set({ below: {} }), grade: null }]) {
    assert.deepEqual(plain(parse(good).controller), good);
  }
  const { CL, ...withoutCL } = active.timings;
  for (const bad of [
    null, { ...controller, status: "denied" }, { ...controller, status: "unsupported" }, { ...noController, status: "" },
    { ...controller, scrambling: 1 }, { ...controller, undecoded: -1 }, { ...controller, grade: 0 },
    { ...controller, seed: 1 }, { ...controller, grade: null }, set({ channels: [] }), set({ channels: ["A", 1] }),
    set({ timings: withoutCL }), set({ timings: { ...active.timings, extra: 1 } }),
    set({ timings: { ...active.timings, CL: -1 } }), set({ timings: { ...active.timings, CL: "16" } }),
    set({ chips: { tWR: 20 } }), set({ below: { tFAW: active.timings.tFAW } }), set({ below: { serial: 27 } }),
    set({ below: ["tFAW"] }), set({ below: [] }), set({ below: null }), set({ extra: 1 }),
    { ...controller, sets: new Array(65).fill(active) },
  ]) assert.equal(parse(bad), null, JSON.stringify(bad)?.slice(0, 160));
});

test("active timings lead with the usual four and list every other one once", () => {
  assert.equal(model.primaryTimings(active), "10-11-12-13");
  const rest = plain(model.otherTimings(active));
  assert.deepEqual(rest.map(t => t.name), names.slice(4));
  assert.deepEqual(rest[0], { name: "CR", clocks: 14 });
  assert.deepEqual(plain(model.fastTimings(active)), [{ name: "tFAW", clocks: 24, minimum: 27 }]);
});

test("device views isolate CPU, graphics and system memory without matching by label", () => {
  const mixed = data(24);
  const board = mixed.groups[0];
  board.kind = "board";
  board.label = "CPU Graphics Memory";
  const sensor = (id, kind, value) => ({ ...board.sensors[0], id, label: id, kind, value });
  const group = (kind, id, ...sensors) => ({ id, label: id, detail: "mock", kind, sensors });
  const dimm = sensor("DIMM", "temperature", 40);
  mixed.groups.push(
    group("cpu_power", "package0", sensor("package power", "power", 47.3)),
    group("cpu", "coretemp", sensor("CPU temp", "temperature", 56)),
    group("memory", "memory:dram", sensor("DRAM", "voltage", 1.35), dimm),
    group("gpu", "card0", sensor("Memory", "temperature", 67), sensor("fan", "fan", 975)),
    group("gpu", "card1", sensor("Memory", "clock", 875), sensor("Total GPU Power Draw", "power", 63)));
  assert.ok(model.snapshot(JSON.stringify(mixed)));
  const before = model.sampleStats(mixed, empty, 1);
  dimm.value = 44;
  const stats = model.sampleStats(mixed, before, 2);
  const rows = (view, folds = empty) => plain(model.table(mixed, stats, folds, view, false));
  const titles = (view, folds) => rows(view, folds).map(row => row.title);
  assert.deepEqual(titles("cpu"), ["package0", "package power", "coretemp", "CPU temp"]);
  assert.deepEqual(titles("graphics"), ["card0", "Memory", "fan", "card1", "Memory", "Total GPU Power Draw"]);
  assert.deepEqual(titles("graphics", { card0: true }), ["card0", "card1", "Memory", "Total GPU Power Draw"]);
  assert.deepEqual(titles("memory"), ["memory:dram", "DRAM", "DIMM"]);
  assert.deepEqual(titles("memory", { "memory:dram": true }), ["memory:dram"]);
  assert.deepEqual(rows("memory")[2], rows("all").find(r => r.title === "DIMM"));
  assert.equal(rows("memory")[2].mean, 42);
  assert.equal(titles("all")[0], board.label);
  for (const view of ["cpu", "graphics", "memory"])
    assert.deepEqual(plain(model.table(data(2), empty, empty, view, false)), []);
});

test("Memory summarizes the inventory independently of live sensors", () => {
  const same = { firmware: true, modules: [dimm, { ...dimm, slot: "DIMM_A2", sizeMiB: 8192 }], spd: [], spdUnreadable: 0 };
  assert.deepEqual(plain(model.memorySummary(same)), { count: 2, mib: 24576, type: "DDR4", configuredMts: 2495 });
  const mixed = { ...same, modules: [dimm, { ...dimm, type: "DDR5", configuredMts: 4800 }] };
  assert.deepEqual(plain(model.memorySummary(mixed)), { count: 2, mib: 32768, type: "", configuredMts: 0 });
  assert.equal(model.timings(eeprom.profiles[0]), "16-18-18-36");
});
