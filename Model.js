var units = { power: "W", voltage: "V", current: "A", vid: "V", limit: "W", temperature: "°C",
             fan: "RPM", clock: "MHz", cpu_clock: "MHz", percent: "%", availability: "" }
var decimals = { power: 1, voltage: 3, current: 3, vid: 3, limit: 1, temperature: 1,
                 fan: 0, clock: 0, cpu_clock: 0, percent: 0, availability: 0 }
var electrical = ["power", "voltage", "current", "vid", "limit", "cpu_clock", "availability"]
var methods = ["reading", "raw", "driver_avg", "limit", "request", "counter", "firmware", "contract", "estimated",
               "hwinfo_profile", "rapl_service", "scaling_clock", "sum", "package_gpu", "bus_clock", "ring_clock"]
var statuses = ["", "denied", "warming", "offline", "sleeping", "unavailable", "sampler_unavailable"]
// The first four are written as one group, such as 16-18-18-38.
var timingNames = ["CL", "tRCD", "tRP", "tRAS", "CR", "tCWL", "tRFC", "tREFI", "tWR", "tRTP", "tWTR", "tWTR_L", "tRRD",
                   "tRRD_L", "tFAW", "tCCD_L", "tCCD_WR_L", "tRDRDDR", "tRDRDDD", "tWRWRDR", "tWRWRDD", "tWRRDDR",
                   "tRDWRSR", "tRDWRDR", "tRDWRDD", "tCKE", "tXP", "tXPDLL", "tPRPDEN", "tMOD", "tMRD", "tZQoper",
                   "tZQCS", "tXSDLL"]

function boundedString(value, n) {
  return typeof value === "string" && value.length <= n
}

function validProfile(row) {
  if (row.kind !== "voltage" || [1, 2, 5, 12].indexOf(row.scale) < 0) return false
  if (row.value === null) return row.rawMv === null
  return Number.isInteger(row.rawMv) && row.rawMv >= 0 && row.rawMv <= 4080
    && row.value === row.rawMv * row.scale / 1000
}

// The system services sample less often than the panel, so their readings carry a time.
function validSampleTime(row) {
  if (row.method === "bus_clock" || row.method === "ring_clock")
    return row.kind === "cpu_clock" && (row.sampleMs === undefined || row.value !== null && inRange(row.sampleMs, 0, Infinity))
  if (row.method !== "rapl_service") return row.sampleMs === undefined
  if (row.kind !== "power") return false
  if (row.value === null) return row.sampleMs === undefined
  return inRange(row.sampleMs, 0, Infinity) && Number.isInteger(row.value * 10) && row.value >= 0 && row.value <= 10000
}

function snapshot(line) {
  if (typeof line !== "string" || line.length > 1048576) return null
  try {
    var data = JSON.parse(line)
    if (!data || data.version !== 1 || !Array.isArray(data.groups) || data.groups.length > 80
        || typeof data.truncated !== "boolean") return null
    var total = 0
    var seenGroups = Object.create(null)
    for (var i = 0; i < data.groups.length; ++i) {
      var g = data.groups[i]
      if (!g || !boundedString(g.id, 4096) || seenGroups[g.id] || !boundedString(g.label, 240)
          || !boundedString(g.detail, 240) || !Array.isArray(g.sensors)) return null
      seenGroups[g.id] = true
      var seenRows = Object.create(null)
      total += g.sensors.length
      if (total > 512) return null
      for (var j = 0; j < g.sensors.length; ++j) {
        var r = g.sensors[j]
        if (!r || !boundedString(r.id, 256) || seenRows[r.id] || !boundedString(r.label, 240)
            || !boundedString(r.source, 144) || !Object.prototype.hasOwnProperty.call(units, r.kind)
            || methods.indexOf(r.method) < 0 || statuses.indexOf(r.status) < 0
            || (r.value !== null && (!Number.isFinite(r.value) || Math.abs(r.value) > 1e9))
            || (r.kind === "availability" && (r.value !== null || ["unavailable", "sleeping"].indexOf(r.status) < 0))
            || (r.kind === "cpu_clock" && r.value !== null && r.value <= 0)
            || (r.coreTempId !== undefined && (r.kind !== "cpu_clock" || !boundedString(r.coreTempId, 256)))
            || (r.sharedPolicy !== undefined && (r.kind !== "cpu_clock" || typeof r.sharedPolicy !== "boolean"))
            || ((r.method === "sum" || r.method === "package_gpu") && (r.kind !== "power" || r.value < 0))
            || (r.method === "hwinfo_profile" && !validProfile(r))
            || !validSampleTime(r)) return null
        seenRows[r.id] = true
      }
    }
    return data
  } catch (error) {
    return null
  }
}

function hasFields(value, keys) {
  return value !== null && typeof value === "object" && Object.keys(value).length === keys.length
    && keys.every(function(key) { return Object.prototype.hasOwnProperty.call(value, key) })
}

function inRange(value, low, high) {
  return Number.isSafeInteger(value) && value >= low && value <= high
}

function optionalNumber(value, low, high) {
  return value === null || inRange(value, low, high)
}

function validTimings(set) {
  return hasFields(set, ["channels", "timings", "chips", "below"])
    && Array.isArray(set.channels) && set.channels.length > 0 && set.channels.length <= 64
    && set.channels.every(function(channel) { return boundedString(channel, 8) && channel.length > 0 })
    && hasFields(set.timings, timingNames) && timingNames.every(function(name) { return inRange(set.timings[name], 0, 65535) })
    && hasFields(set.chips, ["tWR", "tRTP"]) && inRange(set.chips.tWR, 1, 255) && inRange(set.chips.tRTP, 1, 255)
    && set.below !== null && typeof set.below === "object" && !Array.isArray(set.below)
    && Object.keys(set.below).every(function(name) {
      return timingNames.indexOf(name) >= 0 && inRange(set.below[name], set.timings[name] + 1, 65535)
    })
}

function validController(c) {
  if (!hasFields(c, ["status", "undecoded", "sets", "grade", "scrambling"])
      || ["", "unsupported", "sampler_unavailable", "undecoded"].indexOf(c.status) < 0
      || !inRange(c.undecoded, 0, 64) || !Array.isArray(c.sets) || c.sets.length > 64
      || (c.status === "") !== (c.sets.length > 0) || !optionalNumber(c.grade, 1, 65534)
      || (c.scrambling !== null && typeof c.scrambling !== "boolean")) return false
  return c.sets.every(function(set) {
    return validTimings(set) && (c.grade !== null || Object.keys(set.below).length === 0)
  })
}

function memory(line) {
  if (typeof line !== "string" || line.length > 1048576) return null
  try {
    var data = JSON.parse(line)
    if (!hasFields(data, ["version", "memory"]) || data.version !== 1) return null
    var m = data.memory
    if (!hasFields(m, ["firmware", "modules", "spd", "spdUnreadable", "controller"]) || typeof m.firmware !== "boolean"
        || !Array.isArray(m.modules) || m.modules.length > 64 || (!m.firmware && m.modules.length)
        || !Array.isArray(m.spd) || m.spd.length > 64 || !inRange(m.spdUnreadable, 0, 64 - m.spd.length)
        || !validController(m.controller)) return null
    var moduleLabels = ["slot", "bank", "type", "form", "manufacturer", "part"]
    var moduleFields = moduleLabels.concat(["sizeMiB", "ranks", "maxMts", "configuredMts", "configuredMv", "manufacturerSource"])
    if (!m.modules.every(function(d) {
      return hasFields(d, moduleFields) && moduleLabels.every(function(key) { return boundedString(d[key], 240) })
        && d.slot.length > 0 && inRange(d.sizeMiB, 1, 0x7fffffff) && optionalNumber(d.ranks, 1, 15)
        && optionalNumber(d.maxMts, 1, 65534) && optionalNumber(d.configuredMts, 1, 65534)
        && optionalNumber(d.configuredMv, 500, 3600)
        && (d.manufacturer ? ["firmware", "part_number"].indexOf(d.manufacturerSource) >= 0 : d.manufacturerSource === "")
    })) return null
    var seen = Object.create(null)
    if (!m.spd.every(function(s) {
      if (!hasFields(s, ["address", "type", "manufacturer", "part", "profiles"])
          || !boundedString(s.address, 11) || !/^[0-9]{1,6}-005[0-7]$/.test(s.address) || seen[s.address]
          || ["DDR4", "DDR5"].indexOf(s.type) < 0 || !boundedString(s.manufacturer, 240) || !boundedString(s.part, 240)
          || !Array.isArray(s.profiles) || s.profiles.length > 3) return false
      seen[s.address] = true
      var profiles = Object.create(null)
      return s.profiles.every(function(p) {
        if (!hasFields(p, ["kind", "number", "rate", "cycles", "mv"])
            || !(p.kind === "jedec" && p.number === 0 || p.kind === "xmp" && s.type === "DDR4" && inRange(p.number, 1, 2))
            || profiles[p.number] || !inRange(p.rate, 800, 16000) || !inRange(p.mv, 500, 3600)
            || !Array.isArray(p.cycles) || p.cycles.length !== 4
            || !p.cycles.every(function(c) { return inRange(c, 1, 2048) })) return false
        profiles[p.number] = true
        return true
      })
    })) return null
    return m
  } catch (error) {
    return null
  }
}

function memorySummary(memory) {
  var modules = memory.modules
  var first = modules[0]
  return { count: modules.length, mib: modules.reduce(function(sum, m) { return sum + m.sizeMiB }, 0),
    type: first && modules.every(function(m) { return m.type === first.type }) ? first.type : "",
    configuredMts: first && modules.every(function(m) { return m.configuredMts === first.configuredMts })
      ? first.configuredMts || 0 : 0 }
}

function timings(profile) { return profile.cycles.join("-") }

function primaryTimings(set) {
  return timingNames.slice(0, 4).map(function(name) { return set.timings[name] }).join("-")
}

function otherTimings(set) {
  return timingNames.slice(4).map(function(name) { return { name: name, clocks: set.timings[name] } })
}

function fastTimings(set) {
  return Object.keys(set.below).map(function(name) {
    return { name: name, clocks: set.timings[name], minimum: set.below[name] }
  })
}

function key(group, row) {
  return JSON.stringify([group.id, row.id])
}

function tracked(row) {
  return row.method !== "limit" && row.method !== "contract"
}

function provenance(row) {
  return JSON.stringify([row.label, row.kind, row.source, row.method, row.method === "hwinfo_profile" ? row.scale : 0,
    row.sharedPolicy === true])
}

// Never treat a missing reading as zero, and don't mix different sources or
// meanings if the collector switches between instantaneous and averaged data.
function sampleStats(data, previous, tick) {
  var output = Object.create(null)
  for (var id in previous) {
    if (tick - previous[id].tick <= 40) output[id] = previous[id]
  }
  data.groups.forEach(function(group) {
    group.sensors.forEach(function(row) {
      var id = key(group, row)
      var fingerprint = provenance(row)
      var before = previous[id]
      if (!tracked(row)) return
      var stamp = row.sampleMs
      var sameSource = before && before.fingerprint === fingerprint
      if (row.value === null || (sameSource && stamp !== undefined && stamp <= before.sampleMs)) {
        if (sameSource) output[id] = Object.assign({}, before, { tick: tick })
        return
      }
      if (!sameSource)
        output[id] = { lo: row.value, hi: row.value, mean: row.value, count: 1,
          tick: tick, fingerprint: fingerprint, sampleMs: stamp }
      else
        output[id] = { lo: Math.min(before.lo, row.value), hi: Math.max(before.hi, row.value),
          mean: before.mean + (row.value - before.mean) / (before.count + 1), count: before.count + 1,
          tick: tick, fingerprint: fingerprint, sampleMs: stamp }
    })
  })
  return output
}

// Device tabs use the collector's identity, not labels like "Memory clock" on a GPU.
function matchesDevice(group, view) {
  if (view === "cpu") return group.kind === "cpu" || group.kind === "cpu_power"
  if (view === "graphics") return group.kind === "gpu"
  if (view === "memory") return group.kind === "memory"
  return true
}

function statusKey(status, source, method) {
  if (status !== "unavailable") return status
  if (source === "nvidia-smi/power.draw") return "nvidia_draw"
  if (source.indexOf("PCI ") === 0) return "no_gpu_sensors"
  if (source === "hwmon / thermal") return "no_board_sensors"
  return method === "sum" ? "incomplete_gpu" : status
}

function table(data, stats, collapsed, view, stale) {
  var rows = []
  if (!data) return rows
  data.groups.forEach(function(group) {
    if (!matchesDevice(group, view)) return
    var paired = Object.create(null)
    if ((view === "all" || view === "cpu") && group.kind === "cpu") {
      var temperatures = Object.create(null)
      group.sensors.forEach(function(row) {
        if (row.kind === "temperature") temperatures[row.id] = true
      })
      group.sensors.forEach(function(row) {
        var id = row.coreTempId
        if (row.kind === "cpu_clock" && temperatures[id])
          paired[id] = Object.prototype.hasOwnProperty.call(paired, id) ? null : row
      })
    }
    var sensors = group.sensors.filter(function(row) {
      if (view === "temperature") return row.kind === "temperature"
      if (view === "electrical") return electrical.indexOf(row.kind) >= 0
      return paired[row.coreTempId] !== row
    })
    if (!sensors.length) return
    var folded = collapsed[group.id] === true
    rows.push({ rowId: JSON.stringify([group.id]), groupId: group.id, isGroup: true, folded: folded,
      title: group.label, detail: group.detail, count: sensors.length, unit: "", places: 0, method: "", status: "",
      hasPairedClock: false, pairedMHz: -1, clockMethod: "", clockSource: "", sharedClock: false,
      hasCurrent: false, hasStats: false, reading: 0, rawMv: -1, profileScale: 0, lo: 0, hi: 0, mean: 0 })
    if (folded) return
    sensors.forEach(function(row) {
      var id = key(group, row)
      var stat = stats[id]
      if (stat && stat.fingerprint !== provenance(row)) stat = null
      var profiled = row.method === "hwinfo_profile"
      var frequency = paired[row.id]
      rows.push({ rowId: id, groupId: group.id, isGroup: false, folded: false, title: row.label,
        detail: row.source, count: 0, unit: units[row.kind],
        places: row.method === "bus_clock" ? 2 : decimals[row.kind],
        method: row.method,
        status: row.status, hasCurrent: !stale && row.value !== null, hasStats: Boolean(stat),
        hasPairedClock: Boolean(frequency), pairedMHz: frequency && !stale && frequency.value !== null ? frequency.value : -1,
        clockMethod: frequency ? frequency.method : "", clockSource: frequency ? frequency.source : "",
        sharedClock: (frequency || row).sharedPolicy === true,
        rawMv: profiled && !stale && row.rawMv !== null ? row.rawMv : -1, profileScale: profiled ? row.scale : 0,
        reading: row.value === null ? 0 : row.value, lo: stat ? stat.lo : 0, hi: stat ? stat.hi : 0, mean: stat ? stat.mean : 0 })
    })
  })
  return rows
}

// Keep delegates and the viewport in place when only the sample values change.
function sync(model, rows) {
  for (var i = 0; i < rows.length; ++i) {
    var row = rows[i]
    if (i >= model.count) {
      model.append(row)
      continue
    }
    if (model.get(i).rowId !== row.rowId) {
      var j = i + 1
      while (j < model.count && model.get(j).rowId !== row.rowId) ++j
      if (j === model.count) {
        model.insert(i, row)
        continue
      }
      model.move(j, i, 1)
    }
    var old = model.get(i)
    for (var field in row) {
      if (old[field] !== row[field]) model.setProperty(i, field, row[field])
    }
  }
  if (model.count > rows.length) model.remove(rows.length, model.count - rows.length)
}
