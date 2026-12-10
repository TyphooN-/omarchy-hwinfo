var units = { power: "W", voltage: "V", current: "A", vid: "V", limit: "W", temperature: "°C",
             fan: "RPM", clock: "MHz", percent: "%" }
var decimals = { power: 1, voltage: 3, current: 3, vid: 3, limit: 1, temperature: 1,
                 fan: 0, clock: 0, percent: 0 }
var electrical = ["power", "voltage", "current", "vid", "limit"]
var methods = ["reading", "raw", "driver_avg", "limit", "request", "counter", "firmware", "contract", "estimated",
               "hwinfo_profile", "rapl_service"]
var statuses = ["", "denied", "warming", "offline", "sleeping", "unavailable", "sampler_unavailable"]

function boundedString(value, n) {
  return typeof value === "string" && value.length <= n
}

function validProfile(row) {
  if (row.kind !== "voltage" || [1, 2, 5, 12].indexOf(row.scale) < 0) return false
  if (row.value === null) return row.rawMv === null
  return Number.isInteger(row.rawMv) && row.rawMv >= 0 && row.rawMv <= 4080
    && row.value === row.rawMv * row.scale / 1000
}

function validRaplService(row) {
  if (row.kind !== "power") return false
  if (row.value === null) return row.sampleMs === undefined
  return Number.isSafeInteger(row.sampleMs) && row.sampleMs >= 0
    && Number.isInteger(row.value) && row.value >= 0 && row.value <= 10000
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
            || (r.method === "hwinfo_profile" && !validProfile(r))
            || (r.method === "rapl_service" && !validRaplService(r))) return null
        seenRows[r.id] = true
      }
    }
    return data
  } catch (error) {
    return null
  }
}

function key(group, row) {
  return JSON.stringify([group.id, row.id])
}

function tracked(row) {
  return row.method !== "limit" && row.method !== "contract"
}

function provenance(row) {
  return JSON.stringify([row.label, row.kind, row.source, row.method, row.method === "hwinfo_profile" ? row.scale : 0])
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
      var stamp = row.method === "rapl_service" ? row.sampleMs : undefined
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

function table(data, stats, collapsed, view, stale) {
  var rows = []
  if (!data) return rows
  data.groups.forEach(function(group) {
    var sensors = view === "all" ? group.sensors : group.sensors.filter(function(row) {
      return view === "temperature" ? row.kind === "temperature" : electrical.indexOf(row.kind) >= 0
    })
    if (!sensors.length) return
    var folded = collapsed[group.id] === true
    rows.push({ rowId: JSON.stringify([group.id]), groupId: group.id, isGroup: true, folded: folded,
      title: group.label, detail: group.detail, count: sensors.length, unit: "", places: 0, method: "", status: "",
      hasCurrent: false, hasStats: false, reading: 0, rawMv: -1, profileScale: 0, lo: 0, hi: 0, mean: 0 })
    if (folded) return
    sensors.forEach(function(row) {
      var id = key(group, row)
      var stat = stats[id]
      if (stat && stat.fingerprint !== provenance(row)) stat = null
      var profiled = row.method === "hwinfo_profile"
      rows.push({ rowId: id, groupId: group.id, isGroup: false, folded: false, title: row.label,
        detail: row.source, count: 0, unit: units[row.kind], places: row.method === "rapl_service" ? 0 : decimals[row.kind],
        method: row.method,
        status: row.status, hasCurrent: !stale && row.value !== null, hasStats: Boolean(stat),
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
