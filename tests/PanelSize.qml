import QtQuick
import QtTest
import Quickshell
import Quickshell.Io

ShellRoot {
  id: test
  property var panel: null
  property int stage: 0
  property int polls: 0
  property string geometry: ""
  property size expanded: Qt.size(0, 0)
  property real frozenRows: 0
  property int startingTick: 0
  property string startingIds: ""
  // Required: the panel under test and a directory for the three frames.
  property string folder: Quickshell.env("HWINFO_SIZE_OUT")
  property string panelUrl: Quickshell.env("HWINFO_PANEL_URL")
  // Optional: a script that exits 0 once exactly argv[1] collectors run.
  property string ownerScript: Quickshell.env("HWINFO_OWNER_PROBE")
  property var input: TestEvent {}
  property var ownerProbe: Process {
    id: owner
    onExited: function(code) {
      if (code !== 0) test.fail("collector ownership or teardown")
      else if (command[3] === "0") test.finish()
    }
  }

  function check(testPassed, message) { if (!testPassed) throw Error(message) }
  function probeOwners(count) {
    if (!ownerScript) return false
    owner.command = ["/usr/bin/python3", "-IB", ownerScript, String(count)]
    owner.running = true
    return true
  }
  function finish() {
    console.info("SIZE_PANEL_OK mouse round trip, keyboard, geometry and retained rows"
      + (ownerScript ? "; collector released" : ""))
    Qt.quit()
  }
  function fail(message) {
    pulse.stop()
    if (panel) panel.close()
    console.error("SIZE_FAIL stage=" + stage + " " + message)
    Qt.exit(1)
  }
  function find(item, predicate) {
    if (!item || !item.visible) return null
    if (predicate(item)) return item
    for (const child of item.children) {
      const match = find(child, predicate)
      if (match) return match
    }
    return null
  }
  function button(pane, label) { return find(pane, i => i.text === label && typeof i.clicked === "function") }
  function fits(item, pane) {
    if (!item || !item.enabled || item.width < item.implicitWidth - 1 || item.height < item.implicitHeight - 1) return false
    const xy = item.mapToItem(pane, 0, 0)
    return xy.x >= -0.5 && xy.y >= -0.5 && xy.x + item.width <= pane.width + 0.5
      && xy.y + item.height <= pane.height + 0.5
  }
  function ids(model) {
    const values = []
    for (let n = 0; n < model.count; n++) values.push(model.get(n).rowId)
    return values.join("\n")
  }
  function table(pane) {
    const view = find(pane, i => i.model === panel.tableModel && typeof i.positionViewAtEnd === "function")
    check(view, "sensor table missing")
    return view
  }
  function scrollBar(view) {
    for (const child of view.children)
      if (typeof child.increase === "function" && child.size !== undefined) return child
    return null
  }
  // The bar appears only for overflow, and its thumb sits inside the table's edge.
  function checkScrollBar(view, name) {
    const bar = scrollBar(view)
    const overflow = view.contentHeight > view.height + 0.5
    check(bar && bar.visible === overflow, name + " scroll bar must show only when rows overflow")
    if (overflow) check(bar.x >= -0.5 && Math.abs(bar.x + bar.width - view.width) <= 0.5
      && bar.contentItem && bar.contentItem.height > 0, name + " scroll bar must sit at the table edge")
  }
  function click(item) {
    check(input.mouseClick(item, item.width / 2, item.height / 2, Qt.LeftButton, Qt.NoModifier, 0), "Qt mouse event delivery")
  }
  function capture(card, name, next) {
    const w = Math.round(card.width)
    const h = Math.round(card.height)
    pulse.stop()
    check(card.grabToImage(function(frame) {
      if (Math.round(card.width) !== w || Math.round(card.height) !== h) {
        test.geometry = ""; pulse.start(); return
      }
      if (!frame.saveToFile(test.folder + "/" + name + ".png")) { test.fail("capture " + name); return }
      console.info("SIZE_CAPTURE " + name + " " + w + "x" + h)
      test.stage = next
      pulse.start()
    }, Qt.size(w, h)), "capture start " + name)
  }

  Timer {
    interval: 100; running: true
    onTriggered: {
      try {
        test.check(test.folder && test.panelUrl, "set HWINFO_PANEL_URL and HWINFO_SIZE_OUT")
        const source = Qt.createComponent(test.panelUrl)
        test.check(source.status === Component.Ready && Quickshell.screens.length, source.errorString())
        test.panel = source.createObject(test, {anchorItem: null, bar: null, screen: Quickshell.screens[0], yielding: true})
        test.check(test.panel, "create panel")
        test.panel.open = true
        test.probeOwners(1)
        pulse.start()
      } catch (error) { test.fail(error) }
    }
  }

  Timer {
    id: pulse
    interval: 110; repeat: true
    onTriggered: {
      const p = test.panel
      try {
        test.check(++test.polls < 70 && !p.failure, p.failure || "size deadline")
        if (test.stage === 9) {
          if (p.backingWindowVisible || owner.running) return
          pulse.stop()
          if (!test.probeOwners(0)) test.finish()
          return
        }
        const pane = p.loadedContent
        if (!pane || !p.backingWindowVisible || p.tick < 2 || owner.running) return
        const card = pane.parent.parent.parent
        if (card.width !== p.contentWidth || card.height !== p.drawnHeight || card.height !== p.contentHeight) {
          test.geometry = ""; return
        }
        const current = [test.stage, card.width, card.height, p.sensorView].join(":")
        if (test.geometry !== current) { test.geometry = current; return }
        if (test.stage === 10) {
          const list = test.table(pane)
          test.check(p.sensorView === "cpu", "CPU selection")
          if (p.latest.cpuPackages?.length) {
            test.check(list.headerItem && list.atYBeginning, "CPU inventory must open at the top")
            const title = test.find(list.headerItem, i => typeof i.text === "string" && i.text.startsWith("Socket "))
            test.check(title && !title.truncated && title.mapToItem(list, 0, 0).y >= -0.5, "clipped CPU identity")
            if (p.latest.cpuPackages[0].caches.some(c => c.type === "Instruction" && c.level === 1)) {
              const instruction = test.find(list.headerItem, i => i.text === "L1 Instruction")
              test.check(instruction && !instruction.truncated && (card.width < 456 || instruction.lineCount === 1),
                "missing or wrapped L1 instruction cache")
            }
            test.checkScrollBar(list, "CPU including caches")
            pane.scrollToEdge(true)
            test.check(list.atYEnd, "End must reach CPU sensors")
            pane.scrollToEdge(false)
            test.check(list.atYBeginning, "Home must return to CPU identity")
          }
          pane.textKey("4", 0)
          test.stage = 8
          return
        }
        if (test.stage === 8) {
          if (!p.memoryData && !p.memoryFailed) return
          const list = test.table(pane)
          test.checkScrollBar(list, "memory including inventory")
          // No live DIMM sensors is valid: the entire view can be a long footer.
          pane.scrollToEdge(true)
          test.check(list.atYEnd, "End must reach stored profiles")
          pane.scrollToEdge(false)
          test.check(list.atYBeginning, "Home must return to the first memory reading or slot summary")
          pane.closeRequested()
          test.stage = 9
          return
        }
        const action = test.button(pane, p.compactSize ? "Expand" : "Compact")
        test.check(test.fits(action, pane), "size action missing or clipped")
        for (const text of ["Electrical", "Temperature", "All sensors", "Memory", "CPU", "Graphics", "Reset stats"]) {
          const item = test.button(pane, text)
          if (!test.fits(item, pane)) {
            const dimensions = item ? [item.mapToItem(pane, 0, 0), item.width, item.height,
              item.implicitWidth, item.implicitHeight, pane.width, pane.height].join(" ") : "missing"
            test.check(false, "clipped toolbar: " + text + " (" + dimensions + ")")
          }
        }
        test.check(card.width <= p.availableCardWidth && card.height <= p.availableCardHeight, "screen fit")

        if (test.stage === 0) {
          test.check(p.compactSize === false, "expanded default")
          test.check(!test.button(pane, "Modules"), "old menu still present")
          for (const [key, label] of [["4", "Memory"], ["5", "CPU"], ["6", "Graphics"]]) {
            pane.textKey(key, 0)
            test.check(test.button(pane, label).selected, label + " shortcut")
          }
          pane.moveRequested(1, 0)
          test.check(p.sensorView === "electrical", "cycle to first view")
          pane.moveRequested(-1, 0)
          test.check(p.sensorView === "graphics", "cycle to last view")
          pane.textKey("3", 0)
          p.fold("memory:dram")
          test.stage = 1
        } else if (test.stage === 1) {
          test.startingTick = p.tick
          test.frozenRows = p.tableModel.count
          test.startingIds = test.ids(p.tableModel)
          test.expanded = Qt.size(card.width, card.height)
          test.checkScrollBar(test.table(pane), "expanded table")
          test.capture(card, "expanded", 2)
        } else {
          test.check(p.sensorView === "all" && p.collapsed["memory:dram"] && p.tableModel.count === test.frozenRows
            && test.ids(p.tableModel) === test.startingIds && p.tick >= test.startingTick
            && Object.keys(p.stats).length > 0, "resize replaced sensors, fold state, view or statistics")
          if (test.stage === 2) {
            test.click(action)
            test.stage = 3
          } else if (test.stage === 3) {
            test.check(p.compactSize && p.compact && card.height < test.expanded.height
              && (p.screen.width < 500 ? card.width === test.expanded.width : card.width < test.expanded.width), "compact dimensions")
            const list = test.find(pane, i => i.model === p.tableModel && typeof i.positionViewAtEnd === "function")
            test.check(list && list.contentHeight > list.height, "compact table must remain scrollable")
            test.checkScrollBar(list, "compact table")
            test.capture(card, "compact", 4)
          } else if (test.stage === 4) {
            test.click(action)
            test.stage = 5
          } else if (test.stage === 5) {
            test.check(!p.compactSize && card.width === test.expanded.width && card.height === test.expanded.height,
              "expand must restore dimensions")
            test.capture(card, "restored", 6)
          } else if (test.stage === 6) {
            pane.textKey("s", Qt.ControlModifier)
            test.check(!p.compactSize, "modified S must not resize")
            pane.textKey("s", 0)
            test.stage = 7
          } else if (test.stage === 7) {
            test.check(p.compactSize, "keyboard shortcut did not resize")
            pane.textKey("5", 0)
            test.stage = 10
          }
        }
      } catch (error) { test.fail(error) }
    }
  }
}
