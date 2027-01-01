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

for (const [kind, unit, places] of [["mib", "MiB", 0], ["mib_per_sec", "MiB/s", 2]]) {
  test(`${unit} readings and counters retain row identity, statistics and device filters`, () => {
    const parse = (value, method, status = "") => {
      const d = data(value, { id: "bytes", label: "Memory", kind, source: "fixture", method, status });
      d.groups[0].kind = "gpu";
      return model.snapshot(JSON.stringify(d));
    };
    for (const method of ["reading", "counter"]) {
      const first = parse(0, method), gap = parse(null, method, "warming"), next = parse(12.5, method);
      assert.ok(first && gap && next, `${kind} ${method} must admit zero, missing and fractional readings`);
      let stats = model.sampleStats(first, empty, 1);
      stats = model.sampleStats(gap, stats, 2);
      assert.equal(model.table(gap, stats, empty, "all", false)[1].hasCurrent, false);
      stats = model.sampleStats(next, stats, 3);
      for (const view of ["all", "graphics"]) {
        const row = model.table(next, stats, empty, view, false)[1];
        assert.deepEqual([row.rowId, row.unit, row.places, row.method, row.lo, row.hi, row.mean],
          ['["group-a","bytes"]', unit, places, method, 0, 12.5, 6.25]);
      }
      for (const view of ["electrical", "temperature", "cpu", "memory"])
        assert.equal(model.table(next, stats, empty, view, false).length, 0);
      assert.equal(parse(-0.01, method), null);
    }
    for (const bad of ["raw", "estimated", "limit", "firmware"]) assert.equal(parse(1, bad), null);
    assert.equal(parse("1", "reading"), null);
  });
}

test("hardware inventory is optional, bounded and independent of live groups", () => {
  const parse = hardware => model.snapshot(JSON.stringify({ version: 1, truncated: false, groups: [], hardware }));
  const section = { kind: "board", title: "Mainboard", fields: [["Model", "<b>Example</b>"]] };
  const kinds = ["system", "cpu", "board", "memory", "gpu", "display", "storage", "network", "audio", "usb", "battery", "pci"];
  const hardware = kinds.map(kind => ({ ...section, kind }));
  assert.equal(parse().hardware, undefined);
  assert.deepEqual(plain(parse([]).hardware), []);
  assert.deepEqual(plain(parse(hardware).hardware), hardware);
  assert.ok(parse(Array(64).fill({ ...section, fields: Array(24).fill(section.fields[0]) })));
  for (const bad of [null, {}, "", [null], [section, {}], Array(65).fill(section)])
    assert.equal(parse(bad), null);
  for (const bad of [{ kind: "unknown" }, { kind: ["board"] }, { other: "unexpected" }, { title: null },
                     { fields: [] }, { fields: {} }, { fields: Array(25).fill(section.fields[0]) }])
    assert.equal(parse([{ ...section, ...bad }]), null);
  for (const bad of [null, {}, "xx", ["key"], ["key", 7], ["key", "value", "extra"]])
    assert.equal(parse([{ ...section, fields: [bad] }]), null);
});

test("health counters use existing inventory kinds and do not create live samples", () => {
  const hardware = [
    { kind: "memory", title: "EDAC memory errors mc3", fields: [["Corrected", "0"]] },
    { kind: "pci", title: "PCIe AER errors 0000:00:01.0", fields: [["Correctable", "5"]] },
    { kind: "cpu", title: "CPU throttle history (max per counter)", fields: [["Core thermal events", "2 (CPU 1)"]] }
  ];
  const data = model.snapshot(JSON.stringify({ version: 1, truncated: false, groups: [], hardware }));
  assert.deepEqual(plain(model.hardwareForView(data.hardware, "memory")), [hardware[0]]);
  assert.deepEqual(plain(model.hardwareForView(data.hardware, "all")), hardware);
  assert.deepEqual(plain(model.sampleStats(data, empty, 1)), {});
  for (const kind of ["edac", "aer"]) {
    const sections = [{ ...hardware[0], kind }];
    assert.equal(model.snapshot(JSON.stringify({ version: 1, truncated: false, groups: [], hardware: sections })), null);
  }
});

test("hardware sections follow device identity, including monitors on Graphics, without becoming sensors", () => {
  const hardware = ["system", "gpu", "cpu", "display", "memory", "gpu", "network"].map((kind, i) =>
    ({ kind, title: "Memory", fields: [["Device", String(i)]] }));
  const d = model.snapshot(JSON.stringify({ version: 1, truncated: false, groups: [], hardware }));
  assert.deepEqual(plain(model.sampleStats(d, empty, 1)), {});
  for (const [view, indices] of Object.entries({ all: [0, 1, 2, 3, 4, 5, 6], graphics: [1, 3, 5],
                                               cpu: [2], memory: [4], electrical: [], temperature: [] })) {
    assert.equal(model.table(d, empty, empty, view, false).length, 0);
    assert.deepEqual(plain(model.hardwareForView(d.hardware, view)), indices.map(i => hardware[i]));
  }
});

test("hardware text counts Unicode scalars and rejects empty, control and malformed text", () => {
  const parse = (title, key, value) => model.snapshot(JSON.stringify({ ...data(1),
    hardware: [{ kind: "display", title, fields: [[key, value]] }] }));
  const long = "🖥".repeat(120), key = "🖥".repeat(48);
  assert.ok(parse(long, key, long));
  assert.equal(parse(long + "!", key, long), null);
  assert.equal(parse(long, key + "!", long), null);
  assert.equal(parse(long, key, long + "!"), null);
  for (const invalid of ["", "   ", "a\nb", "a\x1bb", "a\x85b", "x\u202ey", "x\u2067y", "\ud800", "a\udc00b"]) {
    assert.equal(parse(invalid, key, long), null);
    assert.equal(parse(long, invalid, long), null);
    assert.equal(parse(long, key, invalid), null);
  }
});

test("hwmon faults and disabled inputs do not enter history or hide other sensors", () => {
  const strings = JSON.parse(fs.readFileSync(path.join(__dirname, "../i18n/en.json"), "utf8"));
  for (const status of ["fault", "disabled"]) {
    const report = data(null, { status, kind: "temperature" });
    report.groups[0].sensors.push({ ...report.groups[0].sensors[0], id: "fan1", kind: "fan", value: 0, status: "" });
    const snap = model.snapshot(JSON.stringify(report));
    assert.ok(snap);
    const stats = model.sampleStats(snap, empty, 1);
    const [, missing, stopped] = model.table(snap, stats, {}, "all", false);
    assert.equal(missing.hasCurrent, false);
    assert.equal(missing.hasStats, false);
    assert.equal(missing.status, status);
    assert.ok(strings["status." + status]);
    assert.ok(stopped.hasCurrent && stopped.hasStats && stopped.reading === 0);
    report.groups[0].sensors[0].value = 127;
    assert.equal(model.snapshot(JSON.stringify(report)), null);
  }
});

test("BMC frames stay outside local devices, preserve units and count a remote sample only once", () => {
  const raw = data(312.4, { method: "bmc", sampleMs: 101, source: "Redfish" });
  raw.groups[0].kind = "bmc";
  const parse = () => model.snapshot(JSON.stringify(raw));
  const valid = parse();
  assert.ok(valid);
  const stats = model.sampleStats(valid, model.sampleStats(valid, empty, 1), 2);
  assert.equal(Object.values(stats)[0].count, 1);
  const rows = view => model.table(valid, stats, {}, view, false);
  assert.equal(rows("cpu").length + rows("memory").length + rows("graphics").length, 0);
  assert.equal(rows("electrical")[1].unit, "W");
  const r = raw.groups[0].sensors[0];
  for (const kind of ["temperature", "fan", "percent", "voltage", "current"]) {
    Object.assign(r, { kind, value: 0 });
    assert.ok(parse());
  }
  assert.equal(parse().groups[0].sensors[0].value, 0);
  r.kind = "cpu_clock";
  r.value = 1000;
  assert.equal(parse(), null);
  Object.assign(r, { kind: "fan", value: null, status: "unavailable" });
  assert.ok(parse());
  delete r.sampleMs;
  assert.equal(parse(), null);
  r.sampleMs = 101;
  raw.groups[0].kind = "cpu";
  assert.equal(parse(), null);
});

test("Electrical includes calculated BMC efficiency, not fan or local percentages", () => {
  const raw = data(87.5, { id: "efficiency.A", label: "PS 1 efficiency (calc)", kind: "percent",
                          method: "bmc", sampleMs: 101, source: "Redfish / efficiency.A" });
  const g = raw.groups[0];
  g.kind = "bmc";
  const psu = g.sensors[0];
  g.sensors.push({ ...psu, id: "fan.B", label: "Fan", value: 40 });
  raw.groups.push({ ...g, kind: "board", id: "local", sensors: [
    { ...psu, method: "reading", source: "hwmon", sampleMs: undefined }
  ] });
  const frame = model.snapshot(JSON.stringify(raw));
  assert.ok(frame);
  const stats = model.sampleStats(frame, model.sampleStats(frame, empty, 1), 2);
  const rows = view => model.table(frame, stats, empty, view, false);
  assert.equal(rows("all").length, 5);
  assert.equal(rows("all")[1].places, 1);
  assert.equal(rows("all")[2].places, 0);
  assert.equal(rows("all")[4].places, 0);
  const electrical = rows("electrical");
  assert.equal(electrical.length, 2);
  assert.equal(electrical[0].count, 1);
  assert.equal(electrical[1].title, psu.label);
  assert.equal(electrical[1].reading, 87.5);
  assert.equal(electrical[1].unit, "%");
  assert.equal(stats[model.key(g, psu)].count, 1);
  assert.equal(rows("temperature").length, 0);
});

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

test("DRAM identity is optional, bounded and separate from the module maker", () => {
  const parse = dram => model.memory(inventory({ firmware: false, modules: [], spd: [{ ...eeprom, dram }],
    spdUnreadable: 0, controller: noController }));
  const good = { manufacturer: "Samsung", densityMbit: 8192, organization: "1Rx8", stepping: "0x00",
    die: "B-die", confidence: "probable", evidence: "Part + XMP", note: "Tight timings" };
  assert.ok(parse(good));
  assert.ok(parse(undefined));
  assert.ok(parse({ ...good, manufacturer: "", densityMbit: null, organization: "", stepping: "",
    die: "", confidence: "unknown", note: "", evidence: "Insufficient evidence" }));
  for (const patch of [{ extra: 1 }, { densityMbit: -1 }, { stepping: "0xFF" }, { organization: "0Rx8" },
      { confidence: "unknown" }, { confidence: "confirmed" }, { die: "" }, { note: "x".repeat(161) }]) {
    assert.equal(parse({ ...good, ...patch }), null);
  }
});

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

test("DDR1 PCI sources keep half-cycle CAS, node identities and separate controller modes", () => {
  const timings = {CL:2.5, tRCD:3, tRP:3, tRAS:8, tRC:11, tRFC:14, tRRD:3, tWR:3, tWTR:2, tRWT:4,
    tCWL:1, CR:2, IdleLimit:32};
  const modes = {Idle:"dynamic", MemClk:"200 MHz", Tref:"7.8 us @ 200 MHz", AsyncLat:"7 ns", RdPreamble:"5.5 ns"};
  const set = {channels:["00:18.2", "00:1f.2"], timings, modes, chips:{}, below:{}};
  const intel = {channels:["00:00.0"], timings:{CL:1.5, tRCD:3, tRP:2, tRAS:5},
    modes:{Idle:"64 cycles", Tref:"7.8 us", tRASmax:"120 us"}, chips:{}, below:{}};
  const parse = (source, s, extra={}, type="DDR") => model.memory(inventory({firmware:true, modules:[{...dimm, type}],
    spd:[], spdUnreadable:0, controller:{...noController, source, type:"DDR1", status:"", sets:[s], ...extra}}));
  for (const [source, good, primary] of [["amd_k8", set, "2.5-3-3-8"], ["intel_845", intel, "1.5-3-2-5"]]) {
    const data = parse(source, good);
    assert.ok(data, source);
    assert.deepEqual(plain(data.controller.sets), [good]);
    assert.equal(model.primaryTimings(data.controller.sets[0]), primary);
    assert.ok(parse(source, good, {}, "DDR1"));
    assert.equal(parse(source, good, {}, "DDR2"), null);
    for (const extra of [{type:"DDR2"}, {grade:200}, {scrambling:true}, {sets:[good,good]}])
      assert.equal(parse(source, good, extra), null);
    for (const bad of [{channels:["A"]}, {channels:["00:17.2"]}, {chips:{tWR:3}}, {below:{tRC:12}}, {modes:{}},
        {modes:{...good.modes, Tref:"arbitrary"}}, {timings:{...good.timings, CLx2:5}}, {timings:{...good.timings, CL:2.25}},
        {timings:{...good.timings, CL:"2.5"}}, {timings:{...good.timings, tRP:2.5}}])
      assert.equal(parse(source, {...good,...bad}), null);
  }
  assert.equal(parse("amd_k8", intel), null);
  assert.equal(parse("intel_845", set), null);
  assert.equal(parse("amd_k8", {...set, timings:{...timings, CL:1.5}}), null);
  assert.equal(model.otherTimings(set).length, 9);
  assert.match(model.modeSummary(set), /RdPreamble=5\.5 ns/);
  const en = require("../i18n/en.json");
  assert.match(en["controller.k8"], /AMD K8.*PCI/);
  assert.match(en["controller.i845"], /Intel 845.*PCI/);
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
  const total = { ...sensor("total/gpu", "power", 63), label: "Total GPU Power Draw", method: "sum", source: "GPU × 2" };
  mixed.groups.push(
    group("cpu_power", "package0", sensor("package power", "power", 47.3)),
    group("cpu", "coretemp", sensor("CPU temp", "temperature", 56)),
    group("memory", "memory:dram", sensor("DRAM", "voltage", 1.35), dimm),
    { ...group("gpu_summary", "graphics:power", total), label: "Graphics Summary" },
    group("gpu", "card0", sensor("Memory", "temperature", 67), sensor("fan", "fan", 975)),
    group("gpu", "card1", sensor("Memory", "clock", 875)));
  assert.ok(model.snapshot(JSON.stringify(mixed)));
  const before = model.sampleStats(mixed, empty, 1);
  dimm.value = 44;
  total.value = 65;
  const stats = model.sampleStats(mixed, before, 2);
  const rows = (view, folds = empty) => plain(model.table(mixed, stats, folds, view, false));
  const titles = (view, folds) => rows(view, folds).map(row => row.title);
  assert.deepEqual(titles("cpu"), ["package0", "package power", "coretemp", "CPU temp"]);
  const summary = ["Graphics Summary", "Total GPU Power Draw"];
  assert.deepEqual(titles("graphics"), [...summary, "card0", "Memory", "fan", "card1", "Memory"]);
  assert.deepEqual(titles("graphics", { card0: true, card1: true }), [...summary, "card0", "card1"]);
  assert.deepEqual(titles("graphics", { "graphics:power": true }),
    ["Graphics Summary", "card0", "Memory", "fan", "card1", "Memory"]);
  const draw = rows("graphics")[1];
  assert.deepEqual([draw.reading, draw.lo, draw.hi, draw.mean], [65, 63, 65, 64]);
  for (const view of ["all", "electrical"])
    assert.deepEqual(rows(view).filter(r => r.method === "sum"), [draw]);
  assert.ok(!titles("temperature").includes("Graphics Summary"));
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

test("stored SPD secondary timings are bounded by generation and formatted separately", () => {
  const parse = (type, profiles) => model.memory(inventory({ firmware: false, modules: [], spdUnreadable: 0,
    controller: noController, spd: [{ ...eeprom, type, profiles }] }));
  const [xmp, base] = eeprom.profiles;
  const d4 = { ...base, secondary: { tRFC1: 560, tRRD_S: 7, tFAW: 34 } };
  assert.ok(parse("DDR4", [xmp, d4]));
  assert.equal(model.timings(d4), "22-22-22-52");
  assert.equal(model.spdSecondary(d4), "tFAW=34 · tRFC1=560 · tRRD_S=7");
  assert.equal(model.spdSecondary(base), "");
  assert.ok(parse("DDR2", [{ ...base, rate: 667, secondary: { tRFC: 87, tWR: 5 } }]));
  assert.ok(parse("DDR3", [{ ...xmp, rate: 1600, secondary: { tCWL: 8, tRC: 33 } }]));
  assert.ok(parse("DDR5", [1, 2, 3].map(number => ({ ...xmp, number, rate: 6000, secondary: { CR: 2 } }))
    .concat({ ...base, rate: 4800, secondary: { tRFCsb: 312, tCCD_M_WR: 8, tRFC1_dlr: 96 } })));
  for (const secondary of [null, [], {}, { tRC: 0 }, { tRC: 1.25 }, { tRC: "20" }, { tRFC1: 8193 },
                           { tREFI: 7000 }, { serial: 42 }, { tRFCsb: 312 }, { CL: 16 }])
    assert.equal(parse("DDR4", [{ ...base, secondary }]), null);
  assert.equal(parse("DDR4", [{ ...xmp, secondary: { tWR: 12 } }]), null);
  assert.equal(parse("DDR2", [{ ...xmp, rate: 667 }]), null);
  assert.equal(parse("DDR5", [{ ...xmp, number: 4 }]), null);
  assert.equal(parse("DDR5", [{ ...xmp, secondary: { CR: 4 } }]), null);
});

test("DDR1 SPD keeps three JEDEC clock points and only CAS may use half cycles", () => {
  const parse = (profiles, type = "DDR1") => model.memory(inventory({ firmware: false, modules: [], spdUnreadable: 0,
    controller: noController, spd: [{ ...eeprom, type, profiles }] }));
  const top = { kind: "jedec", number: 0, rate: 333, cycles: [2.5, 3, 3, 7], mv: 2500,
                secondary: { tRC: 10, tRFC: 13, tRRD: 2 } };
  const middle = { kind: "jedec", number: 0, rate: 267, cycles: [2, 3, 2, 6], mv: 2500 };
  const low = { ...middle, rate: 200, cycles: [1.5, 2, 2, 4] };
  const points = [top, middle, low];
  const result = parse(points);
  assert.ok(result);
  assert.deepEqual(plain(result.spd[0].profiles), points);
  assert.deepEqual(plain(result.controller), noController);
  assert.equal(model.timings(result.spd[0].profiles[0]), "2.5-3-3-7");
  assert.equal(model.spdSecondary(top), "tRC=10 · tRFC=13 · tRRD=2");
  assert.ok(parse([top, low])); // missing CL X-0.5 must not shift X-1
  assert.ok(parse([{ ...middle, rate: 126, cycles: [1, 1, 1, 3] }]));
  assert.ok(parse([{ ...middle, rate: 667, cycles: [4, 6, 5, 14] }]));
  assert.ok(parse([{ ...middle, rate: 667, cycles: [4, 22, 22, 85], secondary: { tRRD: 22, tRC: 85, tRFC: 85 } }]));
  for (const points of [[top, top], [middle, top], [top, low, middle], [top, { ...low, cycles: [1, 2, 2, 4] }],
                        [top, middle, low, { ...low, cycles: [1, 2, 2, 4] }]]) assert.equal(parse(points), null);
  for (const patch of [{ kind: "xmp", number: 1 }, { kind: "expo", number: 1 }, { number: 1 }, { mv: 1800 },
                       { rate: 125 }, { rate: 668 }, { cycles: [2, 2.5, 2, 4] }, { cycles: [2, 2, 2, 0] },
                       { cycles: [2, 23, 2, 4] }, { cycles: [2, 2, 2, 86] }, { secondary: { tRFC: 86 } },
                       { secondary: { tWR: 1 } }, { secondary: { tRFC1: 12 } }, { secondary: { tRRD: 1.5 } }])
    assert.equal(parse([{ ...middle, ...patch }]), null, JSON.stringify(patch));
  for (const cl of [0.5, 1.25, 4.5, "2.5", true, null])
    assert.equal(parse([{ ...middle, cycles: [cl, 3, 3, 7] }]), null);
  assert.equal(parse([top], "DDR"), null);
  for (const type of ["DDR2", "DDR3", "DDR4", "DDR5"]) {
    const base = { ...middle, rate: 800 };
    assert.ok(parse([base], type));
    assert.equal(parse([{ ...base, cycles: top.cycles }], type), null);
    assert.equal(parse([base, { ...base, cycles: [1, 2, 2, 4] }], type), null);
  }
});

test("legacy SPD shows DDR2 and DDR3 without treating a profile as controller data", () => {
  const parse = (type, rate) => model.memory(inventory({ firmware: false, modules: [], spdUnreadable: 0,
    controller: noController, spd: [{ ...eeprom, type, profiles: [{ ...eeprom.profiles[1], rate }] }] }));
  assert.ok(parse("DDR2", 400));
  assert.ok(parse("DDR3", 1333));
  assert.equal(parse("DDR4", 400), null);
  assert.equal(parse("DDR2", 100), null);
});

test("Xeon DDR3 accepts only its own timing fields and no DDR4 minima or MR0", () => {
  const timings = {CL:9, tRCD:9, tRP:9, tRAS:24, CR:2, tCWL:7, tRFC:173, tREFI:5200,
                   tWR:10, tRTP:5, tWTR:5, tRRD:5, tFAW:20, tCKE:3};
  const good = {channels:["7f A", "ff A"], timings, chips:{}, below:{}};
  const parse = (set, extra={}) => model.memory(inventory({firmware:false, modules:[], spd:[], spdUnreadable:0,
    controller:{...noController, status:"", source:"xeon_ddr3", type:"DDR3", sets:[set], ...extra}}));
  assert.ok(parse(good));
  assert.equal(model.primaryTimings(good), "9-9-9-24");
  assert.equal(model.otherTimings(good).length, 10);
  assert.equal(parse(good, {grade:1600}), null);
  assert.equal(parse(good, {type:"DDR4"}), null);
  assert.equal(parse({...good, chips:active.chips}), null);
  assert.equal(parse({...good, timings:{...timings, tCCD_L:6}}), null);
  const extended = {...timings, tPRPDEN:2, tCCD:6, tRDRDDR:6, tRDRDDD:7, tWRWRDR:8, tWRWRDD:9,
    tWRRDSR:16, tWRRDDR:15, tWRRDDD:8, tXP:3, tXPDLL:10, tCS_OE:6, tODT_OE:5, OREFNI:63,
    tREFIx9:71680, tMOD:12, tZQoper:256, tXS:180, tXSDLL:512, tZQCS:64, tZQCSperiod:85196800,
    tSTAB:4007, tMRD_RDIMM:8, tCKOFF:5, tMRD:4};
  assert.ok(parse({...good, timings:extended}));
  assert.deepEqual(plain(model.otherTimings({...good, timings:extended})).map(t => t.name).sort(),
    Object.keys(extended).slice(4).sort());
  const {tPRPDEN, ...v1} = extended;
  assert.ok(parse({...good, timings:{...v1, tRDWRSR:11, tRDWRDR:9, tRDWRDD:10}}));
  for (const bad of [{tREFIx9:130049}, {tZQCSperiod:2139029761}, {tCWL:0}, {tXS:1.5},
                     {tMRD:-1}, {tCCD_L:7}, {CL:undefined}]) {
    assert.equal(parse({...good, timings:{...extended, ...bad}}), null);
  }
});

test("CoreFreq shows split read/write delay, PHY and wide refresh without inventing DDR4 values", () => {
  const timings = {CL:30, tRCD_RD:38, tRCD_WR:36, tRP:38, tRAS:80, tREFI:120000, tPHYRDL:36, tRFCsb:210};
  const good = {channels:["MC0:0"], timings, chips:{}, below:{}, modes:{GDM:"ON", BGS:"OFF", BGS_ALT:"OFF", PDM:"0:F:0"}};
  const parse = (set, extra={}) => model.memory(inventory({firmware:false, modules:[], spd:[], spdUnreadable:0,
    controller:{...noController, status:"", source:"corefreq", type:"DDR5", sets:[set], ...extra}}));
  assert.ok(parse(good));
  assert.equal(model.primaryTimings(good), "30-38/36-38-80");
  assert.equal(model.modeSummary(good), "GDM=ON · BGS=OFF · BGS_ALT=OFF · PDM=0:F:0");
  const { tRCD_WR, ...unreported } = timings;
  assert.equal(model.primaryTimings({timings:unreported}), "30-38/—-38-80");
  assert.equal(parse({...good, channels:["MC0:0", "MC0:0"]}), null);
  assert.equal(parse({...good, timings:{...timings, tREFI:1048576}}), null);
  assert.deepEqual(plain(model.otherTimings(good)).map(t => t.name).sort(), ["tPHYRDL", "tREFI", "tRFCsb"]);
  for (const extra of [{type:"DDR4"}, {grade:3200}, {scrambling:true}, {source:"other"}]) assert.equal(parse(good, extra), null);
  for (const change of [{channels:["bad"]}, {chips:active.chips}, {modes:{BGS:"?"}}, {timings:{...timings, seed:7}},
                        {timings:{...timings, CL:0}}, {timings:{...timings, tRCD:38}}, {timings:{...timings, tREFI:-1}}])
    assert.equal(parse({...good,...change}), null);
});

test("EXPO and XMP can share numbers but must not overlap physical SPD blocks", () => {
  const parse = (type, profiles) => model.memory(inventory({ firmware: false, modules: [], spdUnreadable: 0,
    controller: noController, spd: [{ ...eeprom, type, profiles }] }));
  const [xmp, base] = eeprom.profiles;
  const expo = { ...xmp, kind: "expo", rate: 6000, secondary: { tRFCsb: 390, tCCD_L_WR2: 27 } };
  assert.ok(parse("DDR5", [xmp, { ...xmp, number: 2 }, expo, { ...expo, number: 2 }, base]));
  assert.equal(parse("DDR5", [expo, expo]), null);
  assert.equal(parse("DDR5", [expo, { ...xmp, number: 3 }]), null);
  assert.equal(parse("DDR5", [{ ...expo, number: 3 }]), null);
  assert.equal(parse("DDR5", [{ ...expo, secondary: { CR: 1 } }]), null);
  assert.equal(parse("DDR4", [{ ...xmp, kind: "expo" }]), null);
});

test("CPU packages are bounded, grouped and independent of telemetry", () => {
  const cache = {level: 1, type: "Data", count: 2, sizeKiB: 32, ways: 8, lineBytes: 64, sharedThreads: 2};
  const pkg = {socket: 0, name: "Xeon", vendor: "GenuineIntel", family: 6, model: 79, stepping: 1,
    microcode: "0xb000040", cores: 2, threads: 4, dies: 1, features: ["AVX2"], caches: [cache]};
  const parse = cpuPackages => model.snapshot(JSON.stringify({...data(2), cpuPackages}));
  assert.ok(parse([pkg, {...pkg, socket: 1, family: null, caches: []}]));
  assert.equal(parse([pkg, pkg]), null);
  for (const change of [{sizeKiB: -1}, {sharedThreads: 5}, {ways: 0}, {type: "wrong"}, {level: 0}])
    assert.equal(parse([{...pkg, caches: [{...cache, ...change}]}]), null);
  assert.equal(parse([{...pkg, features: ["bad\ntext"]}]), null);
  assert.ok(model.snapshot(JSON.stringify(data(2))));
});

test("AMD UMC keeps per-CS refresh, zero timings and the active bank", () => {
  const timings = {CL:36, tRCD_RD:34, tRCD_WR:32, tRP:34, tRAS:64, tWRRD:0, tPHYWRD:0,
    tPOWERDOWN:3, tFAW_DLR:15, tRDPOST:0, tPRE_PD:2, tWRMPR:23, tRFC1:818, tREFSBRD:60};
  const good = {channels:["UMC11:P2:CS0"], timings, chips:{}, below:{}, modes:{GDM:"ON"}};
  const parse = (set, extra={}) => model.memory(inventory({firmware:false, modules:[], spd:[], spdUnreadable:0,
    controller:{...noController, status:"", source:"amd_umc", type:"DDR5", sets:[set], ...extra}}));
  assert.ok(parse(good));
  assert.equal(model.modeSummary(good), "GDM=ON");
  assert.equal(model.otherTimings(good).find(t => t.name === "tWRRD").clocks, 0);
  for (const change of [{channels:["UMC12:P1"]}, {channels:["UMC0:P4"]}, {channels:["UMC0:P1:CS4"]},
      {channels:["UMC1:P2:CS0", "UMC1:P2:CS0"]}, {modes:{}}, {timings:{...timings, tRFC4:32}},
      {timings:{...timings, tRAS:0}}, {timings:{...timings, bad:1}}]) assert.equal(parse({...good,...change}), null);
  assert.equal(parse(good, {type:"DDR3"}), null);
  assert.equal(parse(good, {type:"DDR4"}), null);
});

test("activity counters warm up without claiming an energy measurement", () => {
  for (const unit of ["%", "MiB/s", "MiB"]) {
    assert.equal(model.statusKey("warming", "/proc/stat", "counter", unit), "dataWarming");
    assert.equal(model.activityCounter("counter", unit), true);
  }
  assert.equal(model.statusKey("warming", "powercap/energy_uj", "counter", "W"), "warming");
  assert.equal(model.activityCounter("counter", "W"), false);
  assert.equal(model.activityCounter("reading", "%"), false);
});
