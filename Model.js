var units = { power: "W", voltage: "V", current: "A", vid: "V", limit: "W", temperature: "°C",
             fan: "RPM", clock: "MHz", cpu_clock: "MHz", percent: "%", mib: "MiB", mib_per_sec: "MiB/s", availability: "" }
var decimals = { power: 1, voltage: 3, current: 3, vid: 3, limit: 1, temperature: 1,
                 fan: 0, clock: 0, cpu_clock: 0, percent: 0, mib: 0, mib_per_sec: 2, availability: 0 }
var electrical = ["power", "voltage", "current", "vid", "limit", "cpu_clock", "availability"]
var methods = ["reading", "raw", "driver_avg", "limit", "request", "counter", "firmware", "contract", "estimated",
               "hwinfo_profile", "rapl_service", "scaling_clock", "sum", "package_gpu", "bus_clock", "ring_clock", "bmc"]
var statuses = ["", "denied", "warming", "offline", "sleeping", "fault", "disabled", "unavailable", "sampler_unavailable"]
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
  if (row.method === "bmc") {
    if (!inRange(row.sampleMs, 0, Infinity)
        || ["power", "voltage", "current", "temperature", "fan", "percent", "availability"].indexOf(row.kind) < 0) return false
    if (row.value === null) return row.status === "unavailable"
    return row.status === "" && (row.kind !== "percent" || row.value <= 100)
      && (["power", "fan", "percent"].indexOf(row.kind) < 0 || row.value >= 0)
  }
  if (row.method === "bus_clock" || row.method === "ring_clock")
    return row.kind === "cpu_clock" && (row.sampleMs === undefined || row.value !== null && inRange(row.sampleMs, 0, Infinity))
  if (row.method !== "rapl_service") return row.sampleMs === undefined
  if (row.kind !== "power") return false
  if (row.value === null) return row.sampleMs === undefined
  return inRange(row.sampleMs, 0, Infinity) && Number.isInteger(row.value * 10) && row.value >= 0 && row.value <= 10000
}

function validCpuPackages(packages) {
  var seen = Object.create(null)
  return Array.isArray(packages) && packages.length <= 64 && packages.every(function(p) {
    if (!p || !inRange(p.socket, 0, 999999) || seen[p.socket] || !boundedString(p.name, 240)
        || !boundedString(p.vendor, 64) || !optionalNumber(p.family, 0, 270) || !optionalNumber(p.model, 0, 255)
        || !optionalNumber(p.stepping, 0, 15) || !boundedString(p.microcode, 18)
        || (p.microcode && !/^0x[0-9a-fA-F]+$/.test(p.microcode)) || !inRange(p.threads, 1, 4096)
        || !optionalNumber(p.cores, 1, p.threads) || !optionalNumber(p.dies, 1, p.threads)
        || !Array.isArray(p.features) || p.features.length > 32
        || !p.features.every(function(f) { return boundedString(f, 24) && /^[a-zA-Z0-9.-]+$/.test(f) })
        || !Array.isArray(p.caches) || p.caches.length > 32) return false
    seen[p.socket] = true
    return p.caches.every(function(c) {
      return c && inRange(c.level, 1, 8) && ["Data", "Instruction", "Unified"].indexOf(c.type) >= 0
        && inRange(c.count, 1, p.threads) && inRange(c.sizeKiB, 1, 1073741824)
        && optionalNumber(c.ways, 1, 65536) && optionalNumber(c.lineBytes, 1, 65536)
        && inRange(c.sharedThreads, 1, p.threads)
    })
  })
}

// The collector counts Unicode scalars, not UTF-16 code units. Reject lone
// surrogates, line breaks, control characters and display direction overrides.
function hardwareText(value, max) {
  if (!boundedString(value, max * 2) || !value.trim()
      || /[\x00-\x1f\x7f-\x9f\u00ad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]/.test(value)) return false
  for (var i = 0, count = 0; i < value.length; ++i) {
    var code = value.codePointAt(i)
    if (++count > max || (code >= 0xd800 && code <= 0xdfff)) return false
    if (code > 0xffff) ++i
  }
  return true
}

function validHardware(sections) {
  var kinds = ["system", "cpu", "board", "memory", "gpu", "display", "storage", "network", "audio", "usb", "battery", "pci"]
  return Array.isArray(sections) && sections.length <= 64 && sections.every(function(section) {
    return hasFields(section, ["kind", "title", "fields"]) && kinds.indexOf(section.kind) >= 0
      && hardwareText(section.title, 120) && Array.isArray(section.fields)
      && section.fields.length > 0 && section.fields.length <= 24 && section.fields.every(function(field) {
        return Array.isArray(field) && field.length === 2 && hardwareText(field[0], 48) && hardwareText(field[1], 120)
      })
  })
}

function snapshot(line) {
  if (typeof line !== "string" || line.length > 1048576) return null
  try {
    var data = JSON.parse(line)
    if (!data || data.version !== 1 || !Array.isArray(data.groups) || data.groups.length > 80
        || typeof data.truncated !== "boolean"
        || (data.hardware !== undefined && !validHardware(data.hardware))
        || (data.cpuPackages !== undefined && !validCpuPackages(data.cpuPackages))) return null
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
            || !boundedString(r.source, 144) || typeof r.kind !== "string" || !Object.prototype.hasOwnProperty.call(units, r.kind)
            || methods.indexOf(r.method) < 0 || statuses.indexOf(r.status) < 0
            || (r.value !== null && (!Number.isFinite(r.value) || Math.abs(r.value) > 1e9))
            || ((r.status === "fault" || r.status === "disabled") && r.value !== null)
            || (r.kind === "availability" && (r.value !== null || ["unavailable", "sleeping"].indexOf(r.status) < 0))
            || (r.kind === "cpu_clock" && r.value !== null && r.value <= 0)
            || ((r.kind === "mib" || r.kind === "mib_per_sec")
                && (r.value < 0 || (r.method !== "reading" && r.method !== "counter")))
            || (r.coreTempId !== undefined && (r.kind !== "cpu_clock" || !boundedString(r.coreTempId, 256)))
            || (r.sharedPolicy !== undefined && (r.kind !== "cpu_clock" || typeof r.sharedPolicy !== "boolean"))
            || ((r.method === "sum" || r.method === "package_gpu") && (r.kind !== "power" || r.value < 0))
            || (r.method === "hwinfo_profile" && !validProfile(r))
            || (g.kind === "bmc") !== (r.method === "bmc") || !validSampleTime(r)) return null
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

var ddr3Names = ["CL", "tRCD", "tRP", "tRAS", "CR", "tCWL", "tRFC", "tREFI", "tWR", "tRTP", "tWTR", "tRRD", "tFAW", "tCKE",
  "tPRPDEN", "tCCD", "tRDRDDR", "tRDRDDD", "tWRWRDR", "tWRWRDD", "tWRRDSR", "tWRRDDR", "tWRRDDD", "tRDWRSR", "tRDWRDR",
  "tRDWRDD", "tXP", "tXPDLL", "tCS_OE", "tODT_OE", "OREFNI", "tREFIx9", "tMOD", "tZQoper", "tXS", "tXSDLL", "tZQCS",
  "tZQCSperiod", "tSTAB", "tMRD_RDIMM", "tCKOFF", "tMRD"]

function validTimings(set, source) {
  return hasFields(set, ["channels", "timings", "chips", "below"])
    && Array.isArray(set.channels) && set.channels.length > 0 && set.channels.length <= 64
    && set.channels.every(function(channel) { return boundedString(channel, 8) && channel.length > 0 })
    && (source === "xeon_ddr3" ? set.timings !== null && typeof set.timings === "object" && !Array.isArray(set.timings)
      && ddr3Names.slice(0, 14).every(function(name) { return Object.prototype.hasOwnProperty.call(set.timings, name) })
      && Object.keys(set.timings).every(function(name) {
        var max = name === "tREFIx9" ? 127 * 1024 : name === "tZQCSperiod" ? 255 * 128 * 65534 : 65535
        return ddr3Names.indexOf(name) >= 0 && inRange(set.timings[name], 1, max)
      })
      && !Array.isArray(set.chips) && hasFields(set.chips, []) && !Array.isArray(set.below) && hasFields(set.below, [])
    : hasFields(set.timings, timingNames) && timingNames.every(function(name) { return inRange(set.timings[name], 0, 65535) })
    && hasFields(set.chips, ["tWR", "tRTP"]) && inRange(set.chips.tWR, 1, 255) && inRange(set.chips.tRTP, 1, 255)
    && set.below !== null && typeof set.below === "object" && !Array.isArray(set.below)
    && Object.keys(set.below).every(function(name) {
      return timingNames.indexOf(name) >= 0 && inRange(set.below[name], set.timings[name] + 1, 65535)
    }))
}

var coreLegacy = [
  "CL", "tRCD", "tRP", "tRAS", "tRRD", "tRFC", "tWR", "tRTPr", "tWTPr", "tFAW", "B2B", "tCWL", "CR", "tREFI",
  "tWRRDDD", "tWRRDDR", "tWRRDSR", "tRDWRDD", "tRDWRDR", "tRDWRSR", "tRDRDDD", "tRDRDDR", "tRDRDSR", "tWRWRDD",
  "tWRWRDR", "tWRWRSR", "tCKE"
]
var coreIntel = [
  "CL", "tRCD_RD", "tRCD_WR", "tRP", "tRAS", "tRRD_S", "tRRD_L", "tFAW", "tWR", "tRTPr", "tWTPr", "tCWL", "tCKE",
  "CR", "tRDRD_SG", "tRDRD_DG", "tRDRD_DR", "tRDRD_DD", "tRDWR_SG", "tRDWR_DG", "tRDWR_DR", "tRDWR_DD", "tWRRD_SG",
  "tWRRD_DG", "tWRRD_DR", "tWRRD_DD", "tWRWR_SG", "tWRWR_DG", "tWRWR_DR", "tWRWR_DD", "tREFI", "tRFC", "tXS", "tXP",
  "tCPDED"
]
var coreZen = [
  "CL", "tRCD_RD", "tRCD_WR", "tRP", "tRAS", "tRC", "tRRD_S", "tRRD_L", "tFAW", "tWTR_S", "tWTR_L", "tWR",
  "tRDRDSCL", "tWRWRSCL", "tCWL", "tRTP", "tRDWR", "tWRRD", "tWRWRSC", "tWRWRSD", "tWRWRDD", "tRDRDSC", "tRDRDSD",
  "tRDRDDD", "tRDRDSC_DLR", "tWRWRSC_DLR", "tWRRDSC_DLR", "tRRD_DLR", "tREFI", "tRFC1", "tRFC2", "tRFCsb", "tRFC4",
  "tRCPB", "tRPPB", "tRDRDBAN", "tWRWRBAN", "tRCPage", "tCKE", "CR", "tMRD", "tMRD_PDA", "tMOD", "tMOD_PDA",
  "tWRMPR", "tSTAG", "tRDDATA", "tPHYWRD", "tPHYWRL", "tPHYRDL", "tXS", "tXP", "tCPDED"
]

function validCoreFreq(c) {
  if (c.status !== "" || !boundedString(c.type, 6) || !/^(LP)?DDR[2-5]$/.test(c.type)) return false
  var seen = Object.create(null)
  var total = c.undecoded
  var legacy = /[23]$/.test(c.type)
  var family = null
  return c.sets.every(function(s) {
    if (!hasFields(s, ["channels", "timings", "modes", "chips", "below"]) || !Array.isArray(s.channels)
        || !s.channels.length || (total += s.channels.length) > 64 || !s.channels.every(function(ch) {
          if (!boundedString(ch, 7) || !/^MC([0-9]|[1-5][0-9]|6[0-3]):([0-9]|1[01])$/.test(ch) || seen[ch]) return false
          seen[ch] = true
          return true
        })) return false
    var t = s.timings, modes = s.modes
    if (!t || typeof t !== "object" || Array.isArray(t) || !modes || typeof modes !== "object" || Array.isArray(modes)
        || Array.isArray(s.chips) || !hasFields(s.chips, []) || Array.isArray(s.below) || !hasFields(s.below, [])) return false
    var names = legacy ? coreLegacy : modes.GDM !== undefined ? coreZen : coreIntel
    if (family && family !== names) return false
    family = names
    if (legacy) {
      if (!hasFields(modes, [])) return false
    } else if (names === coreZen) {
      if (!hasFields(modes, ["BGS", "BGS_ALT", "GDM", "PDM"])
          || ![modes.BGS, modes.BGS_ALT, modes.GDM].every(function(v) { return v === "ON" || v === "OFF" })
          || !boundedString(modes.PDM, 6) || !/^([0-9]|1[0-5]):[FP]:[01]$/.test(modes.PDM)
          || (/4$/.test(c.type) ? t.tRFCsb : t.tRFC4) !== undefined) return false
    } else if (!hasFields(modes, []) && !(hasFields(modes, ["Gear"]) && ["1", "2", "4"].indexOf(modes.Gear) >= 0)) return false
    return ["CL", legacy ? "tRCD" : "tRCD_RD", "tRP", "tRAS"].every(function(name) { return inRange(t[name], 1, 1023) })
      && Object.keys(t).every(function(name) {
        var ban = name === "tRDRDBAN" || name === "tWRWRBAN"
        var max = ban ? 9 : name === "CR" ? 3 : name === "tREFI" ? 1048575 : 65535
        return names.indexOf(name) >= 0 && inRange(t[name], ban ? 0 : 1, max)
      })
  })
}

var umcCommon = ("CL tRAS tRCD_RD tRCD_WR tRP tRC CR tRRD_S tRRD_L tRRD_DLR tRTP tFAW tFAW_SLR tFAW_DLR "
  + "tCWL tWTR_S tWTR_L tWR tPPD tRCPage tRDRDDD tRDRDSD tRDRDSC tRDRDSC_DLR tRDRDSCL "
  + "tWRWRDD tWRWRSD tWRWRSC tWRWRSC_DLR tWRWRSCL tWRRD tRDWR tWRRDSC_DLR tZQCS tZQoper "
  + "tREFI tMRD tMOD tMRD_PDA tMOD_PDA tXS tDLL tALERT_CRC tALERT_PARITY tRANK_BUSY tPD "
  + "tPOWERDOWN tPRE_PD tSTAG tXP tCACSH tCPDED tCKE tRDDATA tPHYWRL tPHYRDL tPHYWRD tPARIN_LAT tWRMPR tRFC1 tRFC2").split(" ")
var umcDdr5 = "tRCPB tRPPB tRDRDBAN tWRWRBAN tSTAGsb tRDPRE tWRPRE tRDPOST tWRPOST tRFCsb tREFSBRD".split(" ")
var umcZero = "tPPD tWRRD tRDRDBAN tWRWRBAN tSTAGsb tPHYWRD tRDPOST tWRPOST".split(" ")

function validUmc(c) {
  if (c.status !== "" || c.undecoded || !boundedString(c.type, 6) || !/^(LP)?DDR[45]$/.test(c.type)) return false
  var names = umcCommon.concat(/5$/.test(c.type) ? umcDdr5 : ["tRFC4"])
  var seen = Object.create(null), bank = Object.create(null)
  return c.sets.every(function(s) {
    if (!hasFields(s, ["channels", "timings", "modes", "chips", "below"]) || !Array.isArray(s.channels)
        || !s.channels.length || s.channels.length > 48 || !hasFields(s.modes, ["GDM"])
        || ["ON", "OFF"].indexOf(s.modes.GDM) < 0 || Array.isArray(s.chips) || !hasFields(s.chips, [])
        || Array.isArray(s.below) || !hasFields(s.below, [])) return false
    var t = s.timings
    if (!t || typeof t !== "object" || Array.isArray(t) || !["CL", "tRCD_RD", "tRP", "tRAS"].every(function(k) {
      return inRange(t[k], 1, k === "tRAS" ? 127 : 63)
    })) return false
    if (!s.channels.every(function(ch) {
      if (!boundedString(ch, 12)) return false
      var match = /^UMC([0-9]|1[01]):P([0-3])(:CS[0-3])?$/.exec(ch)
      if (!match || seen[ch] || !!match[3] !== (t.tRFC1 !== undefined)) return false
      var id = match[1], key = match[2] + (match[3] ? "rank" : "channel")
      if (bank[id] && bank[id] !== key) return false
      bank[id] = key
      seen[ch] = true
      return true
    })) return false
    return Object.keys(t).every(function(k) {
      if ((k.indexOf("tRFC") === 0 || k === "tREFSBRD") && t.tRFC1 === undefined) return false
      var max = k === "CR" ? 2 : k === "tRCD_WR" ? 63 : 65535
      return names.indexOf(k) >= 0 && inRange(t[k], umcZero.indexOf(k) < 0 ? 1 : 0, max)
    })
  })
}

function validDdr1Controller(c) {
  if (c.type !== "DDR1" || c.status !== "") return false
  var k8 = c.source === "amd_k8", seen = Object.create(null), total = c.undecoded
  return c.sets.every(function(s) {
    if (!hasFields(s, ["channels", "timings", "modes", "chips", "below"]) || !Array.isArray(s.channels)
        || !s.channels.length || (total += s.channels.length) > (k8 ? 8 : 1)
        || !s.channels.every(function(addr) {
          if (!boundedString(addr, 7) || seen[addr] || (k8 ? !/^00:1[89a-f]\.2$/.test(addr) : addr !== "00:00.0")) return false
          seen[addr] = true
          return true
        }) || Array.isArray(s.chips) || !hasFields(s.chips, []) || Array.isArray(s.below) || !hasFields(s.below, [])) return false
    var t = s.timings, m = s.modes
    var primary = ["CL", "tRCD", "tRP", "tRAS"]
    if (!k8) {
      var pe = m && m.tRASmax !== undefined
      return hasFields(t, primary) && (pe ? [1.5, 2, 2.5] : [2, 2.5]).indexOf(t.CL) >= 0
        && inRange(t.tRCD, 2, 3) && inRange(t.tRP, 2, 3) && inRange(t.tRAS, 5, pe ? 8 : 7)
        && hasFields(m, pe ? ["Idle", "Tref", "tRASmax"] : ["Idle", "Tref"]) && (!pe || m.tRASmax === "120 us")
        && ["infinite", "0 cycles", "8 cycles", "16 cycles", "64 cycles"].indexOf(m.Idle) >= 0
        && ["15.6 us", "7.8 us", "64 us", "64 cycles"].indexOf(m.Tref) >= 0
    }
    return hasFields(t, primary.concat(["tRC", "tRFC", "tRRD", "tWR", "tWTR", "tRWT", "tCWL", "CR", "IdleLimit"]))
      && [2, 2.5, 3].indexOf(t.CL) >= 0 && inRange(t.tRCD, 2, 6) && inRange(t.tRP, 2, 6) && inRange(t.tRAS, 5, 15)
      && inRange(t.tRC, 7, 13) && inRange(t.tRFC, 9, 24) && inRange(t.tRRD, 2, 4) && inRange(t.tWR, 2, 3)
      && inRange(t.tWTR, 1, 2) && inRange(t.tRWT, 1, 6) && inRange(t.tCWL, 1, 2) && inRange(t.CR, 1, 2)
      && [0, 4, 8, 16, 32, 64, 128, 256].indexOf(t.IdleLimit) >= 0
      && hasFields(m, ["Idle", "MemClk", "Tref", "AsyncLat", "RdPreamble"]) && ["static", "dynamic"].indexOf(m.Idle) >= 0
      && ["100 MHz", "133 MHz", "166 MHz", "200 MHz"].indexOf(m.MemClk) >= 0
      && boundedString(m.Tref, 20) && /^(15\.6|7\.8|3\.9) us @ (100|133|166|200) MHz$/.test(m.Tref)
      && boundedString(m.AsyncLat, 5) && /^([0-9]|1[0-5]) ns$/.test(m.AsyncLat)
      && boundedString(m.RdPreamble, 6) && /^[2-9](\.5)? ns$/.test(m.RdPreamble)
  })
}

function validController(c) {
  var required = ["status", "undecoded", "sets", "grade", "scrambling"]
  var ddr1 = c && (c.source === "amd_k8" || c.source === "intel_845")
  if (ddr1 || c && (c.source === "xeon_ddr3" || c.source === "corefreq" || c.source === "amd_umc")) {
    if ((c.source === "xeon_ddr3" && c.type !== "DDR3") || c.grade !== null || c.scrambling !== null) return false
    required = required.concat(["source", "type"])
  }
  if (!hasFields(c, required)
      || ["", "unsupported", "sampler_unavailable", "undecoded"].indexOf(c.status) < 0
      || !inRange(c.undecoded, 0, 64) || !Array.isArray(c.sets) || c.sets.length > 64
      || (c.status === "") !== (c.sets.length > 0) || !optionalNumber(c.grade, 1, 65534)
      || (c.scrambling !== null && typeof c.scrambling !== "boolean")) return false
  if (ddr1) return validDdr1Controller(c)
  if (c.source === "amd_umc") return validUmc(c)
  if (c.source === "corefreq") return validCoreFreq(c)
  return c.sets.every(function(set) {
    return validTimings(set, c.source) && (c.grade !== null || Object.keys(set.below).length === 0)
  })
}

function revisionCode(value) {
  return boundedString(value, 4) && /^0x[0-9A-F]{2}$/.test(value) && value !== "0xFF"
}

function validDram(d, type) {
  if (!hasFields(d, ["manufacturer", "densityMbit", "organization", "stepping", "die", "confidence", "evidence", "note"])
      || ["DDR3", "DDR4", "DDR5"].indexOf(type) < 0
      || !boundedString(d.manufacturer, 32) || !boundedString(d.die, 32)
      || !boundedString(d.note, 160) || !boundedString(d.evidence, 96) || !d.evidence
      || !boundedString(d.organization, 5) || d.organization && !/^[1-8]Rx(4|8|16|32)$/.test(d.organization)
      || d.stepping !== "" && (type === "DDR3" || !revisionCode(d.stepping))
      || d.densityMbit !== null && [256,512,1024,2048,4096,8192,12288,16384,24576,32768,49152,65536].indexOf(d.densityMbit) < 0) return false
  if (d.confidence === "unknown") return !d.die && !d.note
  return (d.confidence === "high" || d.confidence === "probable")
    && !!(d.die && d.manufacturer && d.densityMbit && d.organization && d.note)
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
    if (m.controller.sets.length && m.modules.some(function(d) {
      var ddr1 = d.type === "DDR" || d.type === "DDR1"
      return m.controller.type === "DDR1" ? d.type !== "" && !ddr1 : ddr1
    })) return null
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
      var keys = ["address", "type", "manufacturer", "part", "profiles"]
      if (s && s.moduleRevision !== undefined) {
        if (s.type !== "DDR4" || !revisionCode(s.moduleRevision)) return false
        keys.push("moduleRevision")
      }
      if (s && s.dram !== undefined) {
        if (!validDram(s.dram, s.type)) return false
        keys.push("dram")
      }
      if (!hasFields(s, keys)
          || !boundedString(s.address, 11) || !/^[0-9]{1,6}-005[0-7]$/.test(s.address) || seen[s.address]
          || ["DDR1", "DDR2", "DDR3", "DDR4", "DDR5"].indexOf(s.type) < 0
          || !boundedString(s.manufacturer, 240) || !boundedString(s.part, 240)
          || !Array.isArray(s.profiles) || s.profiles.length > (s.type === "DDR5" ? 5 : 3)) return false
      seen[s.address] = true
      var profiles = Object.create(null)
      return s.profiles.every(function(p, i) {
        var fields = ["kind", "number", "rate", "cycles", "mv"]
        if (p && p.secondary !== undefined) {
          if (!validSpdSecondary(s.type, p.kind, p.secondary)) return false
          fields.push("secondary")
        }
        if (!hasFields(p, fields) || !Array.isArray(p.cycles) || p.cycles.length !== 4) return false
        if (s.type === "DDR1") {
          // JEDEC #0 can occur at X, X-0.5 and X-1 only. Each point is identified by CL.
          var cl = p.cycles[0]
          return p.kind === "jedec" && p.number === 0 && p.mv === 2500 && inRange(p.rate, 126, 667)
            && typeof cl === "number" && inRange(cl * 2, 2, 8)
            && (!i || cl < s.profiles[i - 1].cycles[0] && cl >= s.profiles[0].cycles[0] - 1)
            // One-byte minima in 0.25 ns or 1 ns units, at tCK >= 3 ns.
            && inRange(p.cycles[1], 1, 22) && inRange(p.cycles[2], 1, 22) && inRange(p.cycles[3], 1, 85)
        }
        if (!(p.kind === "jedec" && p.number === 0 || p.kind === "xmp" && s.type !== "DDR2"
                 && inRange(p.number, 1, s.type === "DDR5" ? 3 : 2)
                 || p.kind === "expo" && s.type === "DDR5" && inRange(p.number, 1, 2))
            || profiles[p.kind + p.number] || !inRange(p.mv, 500, 3600)
            || !inRange(p.rate, s.type === "DDR2" ? 400 : 800, s.type === "DDR2" ? 1333 : 16000)
            || !p.cycles.every(function(c) { return inRange(c, 1, 2048) })) return false
        profiles[p.kind + p.number] = true
        return !(profiles.xmp3 && (profiles.expo1 || profiles.expo2))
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

function validSpdSecondary(type, kind, values) {
  if (!values || typeof values !== "object" || Array.isArray(values)) return false
  var keys = Object.keys(values)
  if (type === "DDR1") return keys.length > 0 && keys.every(function(key) {
    return ["tRC", "tRFC", "tRRD"].indexOf(key) >= 0 && inRange(values[key], 1, key === "tRRD" ? 22 : 85)
  })
  var names = ["tRC"]
  if (type === "DDR2" || type === "DDR3") {
    names = names.concat(["tRFC", "tRRD", "tWR", "tWTR", "tRTP"])
    if (type === "DDR3") {
      names.push("tFAW")
      if (kind === "xmp") names.push("tCWL")
    }
  } else {
    names = names.concat(["tRFC1", "tRFC2", "tRRD_L", "tFAW"])
    if (type === "DDR4") {
      names = names.concat(["tRFC4", "tRRD_S"])
      if (kind === "jedec") names = names.concat(["tCCD_L", "tWR", "tWTR_S", "tWTR_L"])
    } else {
      names = names.concat(["tWR", "tRFCsb", "tRTP", "tCCD_L", "tCCD_L_WR", "tCCD_L_WR2", "tCCD_L_WTR", "tCCD_S_WTR"])
      if (kind === "xmp") names.push("CR")
      if (kind === "jedec") names = names.concat(["tRFC1_dlr", "tRFC2_dlr", "tRFCsb_dlr", "tCCD_M", "tCCD_M_WR", "tCCD_M_WTR"])
    }
  }
  return keys.length > 0 && keys.every(function(key) {
    return names.indexOf(key) >= 0 && inRange(values[key], 1, key === "CR" ? 3 : key.indexOf("tRFC") === 0 ? 8192 : 2048)
  })
}

function spdSecondary(profile) {
  return Object.keys(profile.secondary || {}).sort().map(function(key) {
    return key + "=" + profile.secondary[key]
  }).join(" · ")
}

function primaryTimings(set) {
  var t = set.timings
  var rcd = t.tRCD_RD === undefined ? t.tRCD : t.tRCD_RD + "/" + (t.tRCD_WR || "—")
  return [t.CL, rcd, t.tRP, t.tRAS].join("-")
}

function modeSummary(set) {
  return Object.keys(set.modes || {}).map(function(name) { return name + "=" + set.modes[name] }).join(" · ")
}

function otherTimings(set) {
  // The validated keys include generation-specific turnarounds and PHY training.
  var primary = ["CL", "tRCD", "tRCD_RD", "tRCD_WR", "tRP", "tRAS"]
  return Object.keys(set.timings).filter(function(name) { return primary.indexOf(name) < 0 })
    .map(function(name) { return { name: name, clocks: set.timings[name] } })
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

// Inventory is not telemetry. Preserve the collector's order and repeated devices.
function hardwareForView(sections, view) {
  if (view === "all") return sections
  if (view !== "cpu" && view !== "memory" && view !== "graphics") return []
  return sections.filter(function(section) {
    return view === "graphics" ? section.kind === "gpu" || section.kind === "display" : section.kind === view
  })
}

// Device tabs use the collector's identity, not labels like "Memory clock" on a GPU.
function matchesDevice(group, view) {
  if (view === "cpu") return group.kind === "cpu" || group.kind === "cpu_power"
  if (view === "graphics") return group.kind === "gpu_summary" || group.kind === "gpu"
  if (view === "memory") return group.kind === "memory"
  return true
}

function activityCounter(method, unit) {
  return method === "counter" && (unit === "%" || unit === "MiB/s" || unit === "MiB")
}

function statusKey(status, source, method, unit) {
  if (status === "warming" && activityCounter(method, unit)) return "dataWarming"
  if (status !== "unavailable") return status
  if (source === "nvidia-smi/power.draw") return "nvidia_draw"
  if (source.indexOf("PCI ") === 0) return "no_gpu_sensors"
  if (source === "hwmon / thermal") return "no_board_sensors"
  return method === "sum" ? "incomplete_gpu" : status
}

function isPsuEfficiency(row) {
  return row.kind === "percent" && row.method === "bmc" && row.id.startsWith("efficiency.")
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
      if (view === "electrical") return electrical.indexOf(row.kind) >= 0 || isPsuEfficiency(row)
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
        places: row.method === "bus_clock" ? 2 : isPsuEfficiency(row) ? 1 : decimals[row.kind],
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
