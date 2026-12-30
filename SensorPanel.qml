import QtQuick
import QtQuick.Controls as Controls
import QtQuick.Layouts
import Quickshell.Io
import qs.Commons as Commons
import qs.Ui as Ui
import "Model.js" as Model

Ui.KeyboardPanel {
  id: root

  property string sensorView: "electrical"
  property bool compactSize: false
  property var collapsed: Object.create(null)
  property var latest: null
  property var stats: Object.create(null)
  property int tick: 0
  property string failure: ""
  property var cpuPackages: []
  property var hardware: []
  property var memoryData: null
  property bool memoryRequested: false
  property bool memoryFailed: false

  readonly property color fg: Commons.Color.popups.text
  readonly property color muted: Qt.alpha(fg, 0.72)
  readonly property int cellWidth: Math.min(Commons.Style.space(84), Math.floor(contentWidth * 0.125))
  readonly property int rowHeight: Math.max(Commons.Style.space(38), Commons.Style.font.body + Commons.Style.font.caption + 8)
  readonly property bool compact: cellWidth < Commons.Style.space(65)
  readonly property var hardwareSections: Model.hardwareForView(hardware, sensorView)
  readonly property bool hasHardware: hardwareSections.length > 0
  readonly property bool showCpuDetails: sensorView === "cpu" && (cpuPackages.length > 0 || hasHardware) && !failure
  readonly property bool showMemory: sensorView === "memory"
  readonly property bool hasDetails: showCpuDetails || showMemory || hasHardware
  readonly property var views: ["electrical", "temperature", "all", "memory", "cpu", "graphics"]
  readonly property var memoryTotals: memoryData ? Model.memorySummary(memoryData) : null
  readonly property var controller: memoryData ? memoryData.controller : null
  readonly property bool hasProfile: latest !== null && latest.groups.some(function(group) {
    return Model.matchesDevice(group, root.sensorView)
      && group.sensors.some(function(row) { return row.method === "hwinfo_profile" })
  })
  readonly property string collectorPath: {
    var url = Qt.resolvedUrl("collector.py").toString()
    return url.startsWith("file:///") ? decodeURIComponent(url.slice(7)) : ""
  }

  padding: Commons.Style.space(14)
  contentWidth: fittedContentWidth(Commons.Style.space(compactSize ? 456 : 678))
  contentHeight: fittedContentHeight(loadedContentHeight, compactSize ? Commons.Style.space(460) : 0)
  focusTarget: loadedContent

  function toggleSize() {
    const atTop = showCpuDetails && loadedContent && loadedContent.atStart
    compactSize = !compactSize
    // A wrapping header changes the ListView origin as the panel narrows.
    if (atTop) Qt.callLater(function() { if (loadedContent) loadedContent.scrollToStart() })
  }

  function requestMemory() {
    if (!open || !showMemory || memoryRequested || memoryFailed) return
    if (collectorPath) memoryRequested = true
    else memoryFailed = true
  }

  function memorySize(mib) {
    return mib >= 1024 ? strings.t("memoryGiB").arg(Commons.I18n.formatNumber(mib / 1024, mib % 1024 ? 2 : 0))
      : strings.t("memoryMiB").arg(Commons.I18n.formatNumber(mib, 0))
  }

  function memoryRate(mts) {
    return mts ? strings.t("memoryMts").arg(Commons.I18n.formatNumber(mts, 0)) : strings.t("memoryUnavailable")
  }

  onShowMemoryChanged: requestMemory()

  function updateTable() {
    Model.sync(telemetry, Model.table(latest, stats, collapsed, sensorView, failure !== ""))
  }

  function acceptSample(line) {
    if (!open || failure) return
    var data = Model.snapshot(line)
    if (!data) return
    watchdog.restart()
    if (!latest) cpuPackages = data.cpuPackages || []
    // Don't rebuild the inventory (or lose its scroll position) on each live reading.
    if (data.hardware && JSON.stringify(data.hardware) !== JSON.stringify(hardware)) hardware = data.hardware
    latest = data
    tick++
    stats = Model.sampleStats(data, stats, tick)
    updateTable()
  }

  function resetStats() {
    if (latest && !failure) {
      stats = Model.sampleStats(latest, Object.create(null), tick)
      updateTable()
    }
  }

  function selectView(view) {
    if (sensorView === view) return
    sensorView = view
    updateTable()
    if (loadedContent) loadedContent.scrollToStart()
  }

  function fold(groupId) {
    if (collapsed[groupId]) delete collapsed[groupId]
    else collapsed[groupId] = true
    updateTable()
  }

  function fail(key) {
    if (!open || failure) return
    failure = key
    watchdog.stop()
    updateTable()
  }

  onOpenChanged: {
    if (open) {
      failure = ""
      latest = null
      cpuPackages = []
      hardware = []
      stats = Object.create(null)
      tick = 0
      memoryData = null
      memoryFailed = false
      updateTable()
      watchdog.restart()
      requestMemory()
    } else {
      watchdog.stop()
      memoryRequested = false
    }
  }

  property QtObject translations: Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }
  property QtObject tableModel: ListModel { id: telemetry }

  // A single sampler instance for the active panel. Nothing is sampled
  // while the panel is closed; destroying the loader stops its child.
  Loader {
    active: root.open && !root.failure && root.collectorPath !== ""
    sourceComponent: Process {
      command: ["/usr/bin/python3", "-IB", root.collectorPath, "--stream"]
      running: true
      stdout: SplitParser { onRead: function(line) { root.acceptSample(line) } }
      onExited: root.fail("stopped")
    }
  }

  property QtObject sampleWatchdog: Timer {
    id: watchdog
    interval: 8000
    onTriggered: root.fail("stalled")
  }

  // Read inventory once on demand, independently of the live stream.
  property QtObject memoryJob: Loader {
    active: root.open && root.memoryRequested
    sourceComponent: Process {
      command: ["/usr/bin/timeout", "--kill-after=1s", "6s", "/usr/bin/python3", "-IB", root.collectorPath, "--memory"]
      running: true
      stdout: StdioCollector { id: inventory; waitForEnd: true }
      onExited: function(code) {
        if (!root.open) return
        root.memoryData = code === 0 ? Model.memory(inventory.text.trim()) : null
        root.memoryFailed = !root.memoryData
      }
    }
  }

  component Label: Text {
    textFormat: Text.PlainText
    color: root.fg
    font.family: Commons.Style.font.family
    font.pixelSize: Commons.Style.font.body
    elide: Text.ElideRight
    verticalAlignment: Text.AlignVCenter
  }

  component ViewButton: Ui.Button {
    required property string modelData
    text: strings.t(modelData)
    horizontalPadding: Commons.Style.space(root.compact ? 3 : 5)
    foreground: root.fg
    focusable: true
    selected: root.sensorView === modelData
    Accessible.role: Accessible.PageTab
    Accessible.name: text
    Accessible.selected: selected
    Accessible.onPressAction: clicked()
    onClicked: root.selectView(modelData)
  }

  component MemoryLabel: Label {
    Layout.fillWidth: true
    wrapMode: Text.Wrap
    color: root.muted
  }

  component MemoryBand: Rectangle {
    property alias text: caption.text
    Layout.fillWidth: true
    implicitHeight: caption.implicitHeight + Commons.Style.space(10)
    color: Qt.alpha(root.fg, 0.065)
    Label {
      id: caption
      anchors.fill: parent
      anchors.leftMargin: Commons.Style.space(8)
      anchors.rightMargin: Commons.Style.space(8)
      font.bold: true
      wrapMode: Text.Wrap
    }
  }

  component HardwareDetails: ColumnLayout {
    id: hardwareDetails
    property alias button: disclosure
    property bool folded: false
    visible: root.hasHardware
    Layout.fillWidth: true
    spacing: Commons.Style.space(6)
    Ui.Button {
      id: disclosure
      Layout.fillWidth: true
      leftAlign: true
      foreground: root.fg
      focusable: true
      text: strings.t("hardwareTitle")
      iconText: hardwareDetails.folded ? (Commons.I18n.rightToLeft ? "‹" : "›") : "⌄"
      tooltipText: strings.t("hardwareTip")
      Accessible.role: Accessible.Button
      Accessible.name: text
      Accessible.description: tooltipText
      Accessible.onPressAction: clicked()
      onClicked: {
        hardwareDetails.folded = !hardwareDetails.folded
        Qt.callLater(root.loadedContent.alignHardware)
      }
      onActiveFocusChanged: if (activeFocus) Qt.callLater(root.loadedContent.alignHardware)
    }
    Repeater {
      model: hardwareDetails.folded ? [] : root.hardwareSections
      ColumnLayout {
        id: section
        required property var modelData
        Layout.fillWidth: true
        spacing: Commons.Style.space(3)
        MemoryBand { text: section.modelData.title }
        Repeater {
          model: section.modelData.fields
          RowLayout {
            id: field
            required property var modelData
            Layout.fillWidth: true
            Layout.leftMargin: Commons.Style.space(8)
            Layout.rightMargin: Commons.Style.space(8)
            spacing: Commons.Style.space(8)
            MemoryLabel {
              Layout.fillWidth: false
              Layout.preferredWidth: Commons.Style.space(root.compact ? 132 : 170)
              Layout.alignment: Qt.AlignTop
              text: field.modelData[0]
            }
            MemoryLabel {
              Layout.alignment: Qt.AlignTop
              color: root.fg
              text: field.modelData[1]
            }
          }
        }
      }
    }
  }

  content: Ui.PanelKeyCatcher {
    id: pane
    anchors.fill: parent
    implicitHeight: layout.implicitHeight

    readonly property bool atStart: list.atYBeginning
    readonly property Item hardwareBlock: !root.hasHardware ? null
      : (root.showCpuDetails ? list.headerItem : list.footerItem)?.hardwareBlock ?? null
    readonly property bool hardwareFocused: !!hardwareBlock && hardwareBlock.button.activeFocus
    function alignHardware() {
      if (hardwareBlock) scrollBy(hardwareBlock.mapToItem(list, 0, 0).y)
    }
    function scrollToStart() {
      list.currentIndex = -1
      scrollToEdge(false)
    }
    function scrollToEdge(end) {
      // Qt's positionViewAt… calls ignore lists with only a header or footer.
      if (!list.count) list.contentY = list.originY + (end ? Math.max(0, list.contentHeight - list.height) : 0)
      else if (end) list.positionViewAtEnd()
      else list.positionViewAtBeginning()
    }
    function scrollBy(distance) {
      // Read the settled origin at the time of the key, not during a header swap.
      var start = list.headerItem ? list.headerItem.y : list.originY
      list.contentY = Math.max(start, Math.min(list.contentY + distance, start + list.contentHeight - list.height))
    }
    function stepGroup(direction) {
      var index = list.currentIndex
      if (index < 0 && direction < 0) index = telemetry.count
      for (var i = index + direction; i >= 0 && i < telemetry.count; i += direction) {
        if (!telemetry.get(i).isGroup) continue
        list.currentIndex = i
        list.positionViewAtIndex(i, ListView.Contain)
        return true
      }
      return false
    }
    function focusGroups() {
      if (!list.activeFocusOnTab) return
      if (hardwareFocused) hardwareBlock.button.focus = false
      list.forceActiveFocus(Qt.ShortcutFocusReason)
      if (list.currentIndex < 0) pane.stepGroup(1)
    }
    function toolbarButtons() {
      var buttons = []
      for (var i = 0; i < tabs.count; ++i) buttons.push(tabs.itemAt(i))
      buttons.push(sizeButton)
      if (reset.enabled) buttons.push(reset)
      return buttons
    }
    Keys.onPressed: function(event) {
      if (event.key === Qt.Key_PageUp) pane.scrollBy(-list.height)
      else if (event.key === Qt.Key_PageDown) pane.scrollBy(list.height)
      else if (event.key === Qt.Key_Home) pane.scrollToEdge(false)
      else if (event.key === Qt.Key_End) pane.scrollToEdge(true)
      else return
      event.accepted = true
    }
    onCloseRequested: root.close()
    onMoveRequested: function(dx, dy) {
      if (dx) {
        var next = (root.views.indexOf(root.sensorView) + dx + root.views.length) % root.views.length
        root.selectView(root.views[next])
        if (tabs.itemAt(next) && pane.toolbarButtons().some(function(button) { return button.activeFocus }))
          tabs.itemAt(next).forceActiveFocus(Qt.ShortcutFocusReason)
      } else {
        // Keep inline details reachable beyond the first and last live groups.
        if (list.activeFocus && !pane.hardwareFocused && (pane.stepGroup(dy) || !root.hasDetails)) return
        pane.scrollBy(dy * root.rowHeight)
      }
    }
    onTabRequested: function(direction) {
      var targets = pane.toolbarButtons()
      if (list.activeFocusOnTab) targets.push(list)
      if (pane.hardwareBlock) targets.push(pane.hardwareBlock.button)
      var index = pane.hardwareFocused ? targets.length - 1 : targets.findIndex(function(target) { return target.activeFocus })
      var next = index < 0 ? (direction > 0 ? 0 : targets.length - 1)
                           : (index + direction + targets.length) % targets.length
      targets[next].forceActiveFocus(Qt.TabFocusReason)
      if (targets[next] === list && list.currentIndex < 0) pane.stepGroup(1)
    }
    onActivateRequested: {
      var button = pane.toolbarButtons().find(function(item) { return item.activeFocus })
      if (pane.hardwareFocused) pane.hardwareBlock.button.clicked()
      else if (button) button.clicked()
      else if (list.activeFocus && list.currentIndex >= 0) {
        var item = telemetry.get(list.currentIndex)
        if (item && item.isGroup) root.fold(item.groupId)
      }
    }
    onTextKey: function(text, modifiers) {
      if (modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)) return
      var index = Number(text) - 1
      if (index >= 0 && index < root.views.length) root.selectView(root.views[index])
      else if (text.toLowerCase() === "s") root.toggleSize()
      else if (reset.enabled && text.toLowerCase() === "r") root.resetStats()
      else if (text.toLowerCase() === "g") pane.focusGroups()
      else if (text.toLowerCase() === "i" && pane.hardwareBlock) {
        pane.hardwareBlock.folded = false
        pane.hardwareBlock.button.forceActiveFocus(Qt.ShortcutFocusReason)
        Qt.callLater(pane.alignHardware)
      }
    }

    ColumnLayout {
      id: layout
      anchors.fill: parent
      spacing: Commons.Style.space(8)

      ColumnLayout {
        Layout.fillWidth: true
        spacing: Commons.Style.space(2)
        Label {
          text: strings.t("title")
          Layout.fillWidth: true
          font.pixelSize: Commons.Style.font.title
          font.bold: true
        }
        Label {
          text: strings.t(root.showMemory ? "memorySubtitle" : root.hasHardware && !telemetry.count ? "hardwareOnly"
            : root.showCpuDetails ? "cpuSubtitle" : root.hasHardware ? "hardwareSubtitle" : "subtitle")
          Layout.fillWidth: true
          color: root.muted
          font.pixelSize: Commons.Style.font.caption
        }
      }

      Flow {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        spacing: Commons.Style.space(root.compact ? 2 : 4)
        Repeater {
          id: tabs
          model: root.views
          delegate: ViewButton {}
        }
        Row {
          spacing: Commons.Style.space(4)
          Ui.Button {
            id: sizeButton
            text: strings.t(root.compactSize ? "expandPanel" : "compactPanel")
            tooltipText: strings.t(root.compactSize ? "expandPanelTip" : "compactPanelTip")
            foreground: root.fg
            focusable: true
            bordered: true
            Accessible.role: Accessible.Button
            Accessible.name: text
            Accessible.description: tooltipText
            Accessible.onPressAction: clicked()
            KeyNavigation.tab: reset.enabled ? reset : (list.activeFocusOnTab ? list : tabs.itemAt(0))
            onClicked: root.toggleSize()
          }
          Ui.Button {
            id: reset
            text: strings.t("reset")
            tooltipText: strings.t("resetTip")
            foreground: root.fg
            focusable: true
            enabled: telemetry.count > 0 && !root.failure
            opacity: enabled ? 1 : 0.5
            bordered: true
            KeyNavigation.tab: list.activeFocusOnTab ? list : tabs.itemAt(0)
            onClicked: root.resetStats()
          }
        }
      }

      // Keep sensor headings with the table, not above unrelated inventory fields.
      Loader {
        Layout.fillWidth: true
        active: !root.hasDetails
        visible: active
        sourceComponent: columns
      }
      Component {
        id: columns
        Rectangle {
          width: list.width
          implicitHeight: Math.max(Commons.Style.space(26), Commons.Style.font.caption + 8)
          color: Qt.alpha(root.fg, 0.065)
          RowLayout {
            anchors.fill: parent
            anchors.leftMargin: Commons.Style.space(8)
            anchors.rightMargin: Commons.Style.space(14)
            spacing: 0
            Label {
              Layout.fillWidth: true
              text: strings.t("sensor")
              color: root.muted
              font.pixelSize: Commons.Style.font.caption
              font.bold: true
            }
            Repeater {
              model: ["current", "minimum", "maximum", "average"]
              Label {
                required property string modelData
                Layout.preferredWidth: root.cellWidth
                text: strings.t(modelData)
                color: modelData === "current" ? root.fg : root.muted
                horizontalAlignment: Text.AlignRight
                font.pixelSize: Commons.Style.font.caption
                font.bold: true
              }
            }
          }
        }
      }

      Item {
        Layout.fillWidth: true
        Layout.fillHeight: true
        // With no delegates the content height is exact, even after swapping a
        // tall footer for a short header without changing the model's count.
        Layout.preferredHeight: telemetry.count > 0
          ? telemetry.count * root.rowHeight + (list.headerItem ? list.headerItem.height : 0)
            + (list.footerItem ? list.footerItem.height : 0)
          : root.hasDetails ? list.contentHeight : Math.max(root.rowHeight * 2, emptyState.implicitHeight + Commons.Style.space(16))

        ListView {
          id: list
          readonly property bool mirrored: LayoutMirroring.enabled
          anchors.fill: parent
          clip: true
          model: telemetry
          reuseItems: true
          keyNavigationEnabled: false
          header: root.showCpuDetails ? cpuDetails : root.hasDetails && telemetry.count ? columns : null
          footer: root.showMemory || (root.hasHardware && !root.showCpuDetails) ? detailsFooter : null
          activeFocusOnTab: root.hasDetails || telemetry.count > 0
          KeyNavigation.tab: pane.hardwareBlock ? pane.hardwareBlock.button : tabs.itemAt(0)
          KeyNavigation.backtab: reset.enabled ? reset : sizeButton
          currentIndex: -1
          boundsBehavior: Flickable.StopAtBounds
          // The view is a focus scope: its focus changes before the disclosure's.
          onActiveFocusChanged: if (activeFocus && currentIndex < 0) Qt.callLater(function() {
            if (list.activeFocus && list.currentIndex < 0 && !pane.hardwareFocused) pane.stepGroup(1)
          })
          Controls.ScrollBar.vertical: Controls.ScrollBar {
            // Qt docks an attached bar using its implicit width, so set the edge
            // for the custom width. The custom thumb has no auto-hide state.
            x: list.mirrored ? 0 : list.width - width
            policy: list.contentHeight > list.height + 0.5 ? Controls.ScrollBar.AlwaysOn : Controls.ScrollBar.AlwaysOff
            width: Commons.Style.space(7)
            contentItem: Rectangle { radius: width / 2; color: Qt.alpha(root.fg, 0.35) }
          }

          delegate: Rectangle {
            id: entry
            required property int index
            required property bool isGroup
            required property bool folded
            required property string groupId
            required property string title
            required property string detail
            required property string method
            required property string status
            required property string unit
            required property int places
            required property int count
            required property bool hasCurrent
            required property bool hasStats
            required property bool hasPairedClock
            required property real pairedMHz
            required property string clockMethod
            required property string clockSource
            required property bool sharedClock
            required property real reading
            required property int rawMv
            required property int profileScale
            required property real lo
            required property real hi
            required property real mean

            width: ListView.view ? ListView.view.width : 0
            height: root.rowHeight
            readonly property bool groupFocused: isGroup && list.activeFocus && !pane.hardwareFocused && index === list.currentIndex
            readonly property bool profiled: method === "hwinfo_profile"
            readonly property bool packageClock: method === "bus_clock" || method === "ring_clock"
            // Long capacities and rates leave little room for units in the numeric cells.
            readonly property bool dataUnit: unit === "MiB" || unit === "MiB/s"
            readonly property string clockCaption: !hasPairedClock ? "" : pairedMHz < 0 ? strings.t("clockUnavailable")
              : strings.t(sharedClock ? (clockMethod === "scaling_clock" ? "clockSharedScaling" : "clockShared")
                : (clockMethod === "scaling_clock" ? "clockScaling" : "clockMHz")).arg(Commons.I18n.formatNumber(pairedMHz, 0))
            readonly property string methodCaption: sharedClock ? strings.t(method === "scaling_clock" ? "sharedScaling" : "sharedPolicy")
              : Model.activityCounter(method, unit) ? strings.t("methods.dataCounter")
              : strings.t(root.compact && method === "scaling_clock" ? "scalingShort" : "methods." + method)
            readonly property string statusCaption: !status ? "" : strings.t("status." + Model.statusKey(status, detail, method, unit))
            readonly property string profileInput: profiled && rawMv >= 0
              ? strings.t("profileInput").arg(Commons.I18n.formatNumber(rawMv / 1000, 3))
                                         .arg(Commons.I18n.formatNumber(profileScale, 0)) : ""
            color: groupFocused ? Commons.Style.focusFillFor(root.fg, Commons.Color.accent)
                           : isGroup ? Qt.alpha(root.fg, groupMouse.containsMouse ? 0.15 : 0.095)
                           : Qt.alpha(root.fg, index % 2 ? 0.022 : 0)
            border.width: groupFocused ? 1 : 0
            border.color: Commons.Color.accent
            Accessible.role: isGroup ? Accessible.Button : Accessible.StaticText
            Accessible.name: isGroup ? title : title + (hasCurrent ? ": " + formatValue(reading, false) : ": —")
            Accessible.description: isGroup ? detail
              : [hasPairedClock ? strings.t("methods." + method) : methodCaption,
                 statusCaption, profileInput, detail,
                 clockCaption, clockSource].filter(Boolean).join(" · ")
            Accessible.onPressAction: if (isGroup) root.fold(groupId)

            function formatValue(value, compact) {
              var number = Commons.I18n.formatNumber(value, places)
              return compact ? number : number + (unit === "%" ? "" : " ") + unit
            }

            RowLayout {
              anchors.fill: parent
              anchors.leftMargin: Commons.Style.space(8)
              anchors.rightMargin: Commons.Style.space(14)
              spacing: 0
              Label {
                visible: entry.isGroup
                Layout.preferredWidth: Commons.Style.space(17)
                text: entry.folded ? (Commons.I18n.rightToLeft ? "‹" : "›") : "⌄"
                color: root.muted
                font.bold: true
              }
              ColumnLayout {
                Layout.fillWidth: true
                Layout.rightMargin: Commons.Style.space(8)
                spacing: 0
                Label {
                  Layout.fillWidth: true
                  text: entry.method === "package_gpu" ? "~ " + entry.title : entry.title
                  font.bold: entry.isGroup
                }
                Label {
                  Layout.fillWidth: true
                  text: entry.isGroup ? entry.detail : entry.profiled ? [
                    strings.t(entry.status ? "status." + entry.status : (root.compact ? "profileCompact" : "methods.hwinfo_profile")),
                    entry.profileInput
                  ].filter(Boolean).join(" · ") : entry.hasPairedClock ? entry.clockCaption : [
                    entry.dataUnit ? entry.unit : "",
                    entry.status ? (root.compact && entry.status === "sampler_unavailable"
                      ? strings.t("status.sampler_unavailable_short") : entry.statusCaption)
                      : entry.method === "bus_clock" && !root.compact ? entry.detail : entry.methodCaption,
                    root.compact ? (entry.dataUnit ? "" : entry.unit) : entry.packageClock || (entry.status === "sampler_unavailable" && entry.method === "rapl_service")
                      ? "" : (entry.method === "firmware" ? "gpu_metrics" : entry.detail)
                  ].filter(Boolean).join(" · ")
                  font.pixelSize: Commons.Style.font.caption
                  color: root.muted
                }
              }
              Label {
                visible: entry.isGroup
                text: Commons.I18n.formatNumber(entry.count)
                color: root.muted
                font.pixelSize: Commons.Style.font.caption
              }
              Repeater {
                model: entry.isGroup ? 0 : 4
                Label {
                  required property int index
                  Layout.preferredWidth: root.cellWidth
                  text: (index === 0 ? entry.hasCurrent : entry.hasStats)
                    ? entry.formatValue([entry.reading, entry.lo, entry.hi, entry.mean][index], root.compact || entry.dataUnit) : "—"
                  horizontalAlignment: Text.AlignRight
                  color: index === 0 && entry.hasCurrent ? Commons.Color.accent : root.muted
                  font.bold: index === 0 && entry.hasCurrent
                  fontSizeMode: Text.HorizontalFit
                  minimumPixelSize: Commons.Style.font.caption
                }
              }
            }
            MouseArea {
              id: groupMouse
              enabled: entry.isGroup
              anchors.fill: parent
              hoverEnabled: entry.isGroup
              cursorShape: entry.isGroup ? Qt.PointingHandCursor : Qt.ArrowCursor
              onClicked: root.fold(entry.groupId)
            }
          }
        }

        Label {
          id: emptyState
          anchors.centerIn: parent
          width: Math.max(0, parent.width - Commons.Style.space(20))
          horizontalAlignment: Text.AlignHCenter
          wrapMode: Text.WordWrap
          color: root.muted
          visible: !root.hasDetails && telemetry.count === 0
          text: strings.t(root.failure || (!root.latest ? "waiting" : root.sensorView === "cpu" ? "emptyCpu"
            : root.sensorView === "graphics" ? "emptyGraphics" : root.sensorView === "temperature" ? "emptyTemperature"
            : root.sensorView === "electrical" ? "emptyElectrical" : "empty"))
        }
      }

      Component {
        id: cpuDetails
        ColumnLayout {
          property alias hardwareBlock: cpuHardware
          x: list.mirrored ? Commons.Style.space(10) : 0
          width: Math.max(0, list.width - Commons.Style.space(10))
          spacing: Commons.Style.space(5)
          Repeater {
            model: root.cpuPackages
            ColumnLayout {
              id: socket
              required property var modelData
              Layout.fillWidth: true
              spacing: Commons.Style.space(4)
              MemoryBand {
                text: [strings.t("cpuSocket").arg(Commons.I18n.formatNumber(socket.modelData.socket)),
                  socket.modelData.name].filter(Boolean).join(" · ")
              }
              MemoryLabel {
                Layout.leftMargin: Commons.Style.space(8)
                color: root.fg
                text: {
                  const p = socket.modelData
                  return [p.cores ? strings.tn("cpuCores", p.cores).arg(Commons.I18n.formatNumber(p.cores)) : "",
                    strings.tn("cpuThreads", p.threads).arg(Commons.I18n.formatNumber(p.threads)),
                    p.dies > 1 ? strings.t("cpuDies").arg(Commons.I18n.formatNumber(p.dies)) : "", p.vendor]
                    .filter(Boolean).join(" · ")
                }
              }
              MemoryLabel {
                Layout.leftMargin: Commons.Style.space(8)
                visible: text.length > 0
                text: {
                  const p = socket.modelData
                  return [p.family !== null ? strings.t("cpuFamily").arg(p.family) : "",
                    p.model !== null ? strings.t("cpuModel").arg(p.model) : "",
                    p.stepping !== null ? strings.t("cpuStepping").arg(p.stepping) : "",
                    p.microcode ? strings.t("cpuMicrocode").arg(p.microcode) : ""].filter(Boolean).join(" · ")
                }
              }
              Repeater {
                model: socket.modelData.caches
                RowLayout {
                  id: cache
                  required property var modelData
                  Layout.fillWidth: true
                  Layout.leftMargin: Commons.Style.space(8)
                  spacing: Commons.Style.space(6)
                  MemoryLabel {
                    Layout.preferredWidth: Commons.Style.space(118)
                    Layout.fillWidth: false
                    color: root.fg
                    font.bold: true
                    text: strings.t("cpuCache" + cache.modelData.type).arg(cache.modelData.level)
                  }
                  MemoryLabel {
                    text: {
                      const c = cache.modelData
                      const size = c.sizeKiB % 1024 === 0 ? root.memorySize(c.sizeKiB / 1024)
                        : strings.t("cpuKiB").arg(Commons.I18n.formatNumber(c.sizeKiB))
                      return [strings.t("cpuInstances").arg(Commons.I18n.formatNumber(c.count)).arg(size),
                        c.ways ? strings.t("cpuWays").arg(Commons.I18n.formatNumber(c.ways)) : "",
                        c.lineBytes ? strings.t(root.compact ? "cpuLineShort" : "cpuLine").arg(Commons.I18n.formatNumber(c.lineBytes)) : "",
                        c.sharedThreads > 1 ? strings.t(root.compact ? "cpuSharedShort" : "cpuShared").arg(Commons.I18n.formatNumber(c.sharedThreads)) : ""]
                        .filter(Boolean).join(" · ")
                    }
                  }
                }
              }
              MemoryLabel {
                Layout.leftMargin: Commons.Style.space(8)
                visible: socket.modelData.features.length > 0
                text: strings.t("cpuFeatures").arg(socket.modelData.features.join("  "))
              }
            }
          }
          HardwareDetails { id: cpuHardware }
          Loader { active: telemetry.count > 0; Layout.fillWidth: true; sourceComponent: columns }
        }
      }

      Component {
        id: detailsFooter
        ColumnLayout {
          property alias hardwareBlock: footerHardware
          x: list.mirrored ? Commons.Style.space(10) : 0
          width: Math.max(0, list.width - Commons.Style.space(10))
          spacing: Commons.Style.space(6)
          HardwareDetails { id: footerHardware }
          Loader { active: root.showMemory; visible: active; Layout.fillWidth: true; sourceComponent: memoryDetails }
        }
      }

      Component {
        id: memoryDetails
        ColumnLayout {
          Accessible.role: Accessible.Pane
          Accessible.name: strings.t("memory")
          spacing: Commons.Style.space(6)
          MemoryLabel {
            visible: !root.memoryData
            text: strings.t(root.memoryFailed ? "memoryFailed" : "memoryLoading")
          }
          MemoryLabel {
            visible: !!root.memoryData && !root.memoryTotals.count
            text: strings.t(root.memoryData && root.memoryData.firmware ? "memoryNoModules" : "memoryNoFirmware")
          }
          MemoryLabel {
            visible: !!root.memoryTotals && root.memoryTotals.count > 0
            text: root.memoryTotals ? strings.t("memoryTotal").arg(Commons.I18n.formatNumber(root.memoryTotals.count, 0))
              .arg(root.memorySize(root.memoryTotals.mib)) : ""
            color: root.fg
            font.bold: true
          }
          MemoryLabel {
            visible: !!root.memoryTotals && root.memoryTotals.configuredMts > 0
            text: root.memoryTotals ? strings.t("memoryConfiguredSpeed").arg(root.memoryRate(root.memoryTotals.configuredMts)) : ""
          }
          MemoryLabel {
            visible: !!root.memoryTotals && root.memoryTotals.configuredMts > 0 && /^DDR[1-5]?$/.test(root.memoryTotals.type)
            text: root.memoryTotals ? strings.t("memoryClock").arg(Commons.I18n.formatNumber(root.memoryTotals.configuredMts / 2, 1)) : ""
          }
          MemoryLabel {
            visible: !!text
            text: root.controller && root.controller.status ? strings.t("controller." + root.controller.status) : ""
          }
          MemoryLabel {
            visible: !!root.controller && !root.controller.source && (!root.controller.status || root.controller.scrambling !== null)
            text: strings.t(!root.controller || root.controller.scrambling === null ? "controller.scramblingUnknown"
              : root.controller.scrambling ? "controller.scramblingOn" : "controller.scramblingOff")
          }
          MemoryLabel {
            visible: !!root.controller && !root.controller.status && root.controller.undecoded > 0
            text: visible ? strings.tn(root.controller.source === "amd_k8" ? "controller.partialNodes" : "controller.partial", root.controller.undecoded)
              .arg(Commons.I18n.formatNumber(root.controller.undecoded, 0)) : ""
          }
          Repeater {
            model: root.controller ? root.controller.sets : []
            ColumnLayout {
              id: channelSet
              required property var modelData
              Layout.fillWidth: true
              spacing: Commons.Style.space(4)
              MemoryBand {
                text: strings.t(root.controller?.source === "corefreq" ? "controller.corefreq"
                  : root.controller?.source === "amd_k8" ? "controller.k8"
                  : root.controller?.source === "intel_845" ? "controller.i845"
                  : root.controller?.source === "amd_umc" ? "controller.umc" : "controller.channels")
                  .arg(root.controller?.type || "DDR4")
                  .arg(channelSet.modelData.channels.join(", "))
              }
              MemoryLabel {
                Layout.leftMargin: Commons.Style.space(8)
                color: root.fg
                text: strings.t(channelSet.modelData.timings.tRCD_RD !== undefined ? "controller.split" : "controller.primary")
                  .arg(Model.primaryTimings(channelSet.modelData))
              }
              GridLayout {
                Layout.fillWidth: true
                Layout.leftMargin: Commons.Style.space(8)
                columns: Math.max(1, Math.min(5, Math.floor(width / Commons.Style.space(126))))
                uniformCellWidths: true
                columnSpacing: Commons.Style.space(6)
                rowSpacing: Commons.Style.space(3)
                Repeater {
                  model: Model.otherTimings(channelSet.modelData)
                  MemoryLabel {
                    required property var modelData
                    readonly property string cycles: Commons.I18n.formatNumber(modelData.clocks, 0)
                    text: modelData.name === "CR" ? strings.t("controller.rate").arg(cycles)
                      : strings.t("controller.timing").arg(modelData.name).arg(cycles)
                  }
                }
              }
              MemoryLabel {
                Layout.leftMargin: Commons.Style.space(8)
                readonly property string modes: Model.modeSummary(channelSet.modelData)
                visible: modes.length > 0
                text: strings.t("controller.modes").arg(modes)
              }
              MemoryLabel {
                Layout.leftMargin: Commons.Style.space(8)
                visible: channelSet.modelData.chips.tWR !== undefined
                text: visible ? strings.t("controller.chips").arg(Commons.I18n.formatNumber(channelSet.modelData.chips.tWR, 0))
                  .arg(Commons.I18n.formatNumber(channelSet.modelData.chips.tRTP, 0)) : ""
              }
              Repeater {
                model: Model.fastTimings(channelSet.modelData)
                MemoryLabel {
                  required property var modelData
                  Layout.leftMargin: Commons.Style.space(8)
                  color: Commons.Color.accent
                  text: root.controller ? strings.t("controller.below").arg(root.controller.grade).arg(modelData.name)
                    .arg(Commons.I18n.formatNumber(modelData.clocks, 0))
                    .arg(Commons.I18n.formatNumber(modelData.minimum, 0)) : ""
                }
              }
            }
          }

          Repeater {
            model: root.memoryData ? root.memoryData.modules : []
            ColumnLayout {
              required property var modelData
              Layout.fillWidth: true
              spacing: Commons.Style.space(3)
              MemoryBand { text: [modelData.slot, root.memorySize(modelData.sizeMiB)].join(" · ") }
              MemoryLabel {
                Layout.leftMargin: Commons.Style.space(8)
                text: [modelData.type, modelData.form, modelData.bank,
                  modelData.ranks ? strings.t("memoryRanks").arg(Commons.I18n.formatNumber(modelData.ranks, 0)) : ""].filter(Boolean).join(" · ")
                visible: text !== ""
              }
              MemoryLabel {
                Layout.leftMargin: Commons.Style.space(8)
                text: strings.t("memoryPart").arg(modelData.part || strings.t("memoryUnavailable"))
                color: root.fg
              }
              MemoryLabel {
                Layout.leftMargin: Commons.Style.space(8)
                text: strings.t(modelData.manufacturerSource === "part_number" ? "memoryMakerMatch" : "memoryMaker")
                  .arg(modelData.manufacturer || strings.t("memoryUnavailable"))
              }
              MemoryLabel {
                Layout.leftMargin: Commons.Style.space(8)
                text: [strings.t("memorySlotConfigured").arg(root.memoryRate(modelData.configuredMts)),
                  strings.t("memorySlotMax").arg(root.memoryRate(modelData.maxMts)), modelData.configuredMv
                    ? strings.t("memorySlotVoltage").arg(Commons.I18n.formatNumber(modelData.configuredMv / 1000, 3)) : ""
                ].filter(Boolean).join(" · ")
              }
            }
          }

          MemoryBand { visible: !!root.memoryData; text: strings.t("memorySPD") }
          MemoryLabel {
            visible: !!root.memoryData && !root.memoryData.spd.some(function(d) { return d.profiles.length })
            text: strings.t("memoryNoProfiles")
          }
          MemoryLabel {
            visible: !!root.memoryData && root.memoryData.spdUnreadable > 0
            text: strings.t("memoryUnreadableSPD")
          }
          MemoryLabel {
            visible: !!root.memoryData && root.memoryData.spd.length > 0
            text: strings.t("memorySPDNote")
            font.pixelSize: Commons.Style.font.caption
          }
          Repeater {
            model: root.memoryData ? root.memoryData.spd : []
            ColumnLayout {
              id: spdDevice
              required property var modelData
              Layout.fillWidth: true
              spacing: Commons.Style.space(3)
              MemoryLabel {
                text: strings.t("memorySPDDevice").arg(spdDevice.modelData.address)
                color: root.fg
                font.bold: true
              }
              readonly property var chip: modelData.dram || null
              MemoryLabel {
                text: [spdDevice.modelData.type, spdDevice.modelData.manufacturer, spdDevice.modelData.part,
                       spdDevice.modelData.moduleRevision ? strings.t("memoryRevision").arg(spdDevice.modelData.moduleRevision) : ""
                      ].filter(Boolean).join(" · ")
              }
              MemoryLabel {
                visible: !!spdDevice.chip
                text: {
                  const c = spdDevice.chip
                  if (!c) return ""
                  const n = c.densityMbit
                  const density = !n ? "" : n >= 1024 ? strings.t("memoryGbit").arg(Commons.I18n.formatNumber(n / 1024, 0))
                    : strings.t("memoryMbit").arg(Commons.I18n.formatNumber(n, 0))
                  return strings.t("memoryChips").arg([c.manufacturer || strings.t("memoryUnknownMaker"), density,
                      c.organization, c.stepping ? strings.t("memoryStepping").arg(c.stepping) : ""].filter(Boolean).join(" · "))
                }
              }
              MemoryLabel {
                visible: !!spdDevice.chip
                text: {
                  const c = spdDevice.chip
                  if (!c) return ""
                  if (!c.die) return strings.t("memoryUnknownDie").arg(c.evidence)
                  return strings.t(c.confidence === "high" ? "memoryHighDie" : "memoryProbableDie").arg(c.die).arg(c.evidence)
                }
                color: spdDevice.chip && spdDevice.chip.die ? root.fg : root.muted
              }
              MemoryLabel {
                visible: !!(spdDevice.chip && spdDevice.chip.note)
                text: visible ? strings.t("memoryHistory").arg(spdDevice.chip.note) : ""
                font.pixelSize: Commons.Style.font.caption
              }
              Repeater {
                model: spdDevice.modelData.profiles
                MemoryLabel {
                  required property var modelData
                  Layout.leftMargin: Commons.Style.space(8)
                  text: (modelData.kind === "expo" ? strings.t("memoryExpo").arg(Commons.I18n.formatNumber(modelData.number, 0))
                    : modelData.kind === "xmp" ? strings.t("memoryXmp").arg(Commons.I18n.formatNumber(modelData.number, 0))
                    : strings.t("memoryJedec")) + ": " + root.memoryRate(modelData.rate) + " · " + Model.timings(modelData)
                    + " · " + strings.t("memoryVolts").arg(Commons.I18n.formatNumber(modelData.mv / 1000, 3))
                    + (modelData.secondary ? "\n" + Model.spdSecondary(modelData) : "")
                }
              }
            }
          }
        }
      }

      ColumnLayout {
        visible: telemetry.count > 0 || !!root.failure || Boolean(root.latest && root.latest.truncated)
        Layout.fillWidth: true
        spacing: Commons.Style.space(2)
        Label {
          Layout.fillWidth: true
          visible: !!root.failure || Boolean(root.latest && root.latest.truncated)
          text: strings.t(root.failure || "truncated")
          wrapMode: Text.WordWrap
          color: Commons.Color.accent
          font.pixelSize: Commons.Style.font.caption
        }
        Label {
          Layout.fillWidth: true
          visible: telemetry.count > 0
          text: strings.t("sessionNote")
          wrapMode: Text.WordWrap
          color: root.muted
          font.pixelSize: Commons.Style.font.caption
        }
        Label {
          Layout.fillWidth: true
          visible: telemetry.count > 0 && !root.showMemory && root.sensorView !== "temperature"
          text: strings.t("powerNote")
          wrapMode: Text.WordWrap
          color: root.muted
          font.pixelSize: Commons.Style.font.caption
        }
        Label {
          Layout.fillWidth: true
          visible: root.sensorView !== "temperature" && root.hasProfile
          text: strings.t("profileNote")
          wrapMode: Text.WordWrap
          color: root.muted
          font.pixelSize: Commons.Style.font.caption
        }
      }
    }
  }
}
