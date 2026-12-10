import QtQuick
import Quickshell

ShellRoot {
  id: root
  property var panel: null
  property string output: Quickshell.env("HWINFO_COMPACT_OUT")
  property int attempts: 0

  function start() {
    const component = Qt.createComponent(Quickshell.env("HWINFO_PANEL_URL"))
    if (component.status === Component.Ready)
      panel = component.createObject(root, { anchorItem: null, bar: null, screen: Quickshell.screens[0], yielding: true,
                                               contentWidth: 420, contentHeight: 380 })
    if (!panel) {
      console.error("HWINFO_COMPACT_ERROR: " + component.errorString().split("\n").join(" | "))
      Qt.callLater(function() { Qt.exit(1) })
      return
    }
    panel.open = true
    capture.start()
  }

  Timer { interval: 500; running: true; onTriggered: root.start() }

  Timer {
    id: capture
    interval: 400
    repeat: true
    onTriggered: {
      root.attempts++
      if (root.panel.failure || root.attempts >= 12) {
        console.error("HWINFO_COMPACT_ERROR: panel did not get live compact readings")
        Qt.exit(1)
        return
      }
      if (!root.panel.latest || !root.panel.compact || !root.panel.loadedContent
          || !root.panel.backingWindowVisible || root.attempts < 3) return
      // Capture the native card, not the user's desktop behind it.
      const card = root.panel.loadedContent.parent.parent.parent
      const started = card.grabToImage(function(result) {
        const saved = result.saveToFile(root.output)
        if (saved)
          console.log("HWINFO_COMPACT_OK " + card.width + "x" + card.height + " rows=" + root.panel.tableModel.count)
        else console.error("HWINFO_COMPACT_ERROR: unable to save card")
        root.panel.close()
        Qt.exit(saved ? 0 : 1)
      })
      if (!started) {
        console.error("HWINFO_COMPACT_ERROR: card was not attached to a window")
        root.panel.close()
        Qt.exit(1)
      } else capture.stop()
    }
  }
}
