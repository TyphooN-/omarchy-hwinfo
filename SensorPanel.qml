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
  property var collapsed: Object.create(null)
  property var latest: null
  property var stats: Object.create(null)
  property int tick: 0
  property string failure: ""

  readonly property color fg: Commons.Color.popups.text
  readonly property color muted: Qt.alpha(fg, 0.72)
  readonly property int cellWidth: Math.min(Commons.Style.space(84), Math.floor(contentWidth * 0.125))
  readonly property int rowHeight: Math.max(Commons.Style.space(38), Commons.Style.font.body + Commons.Style.font.caption + 8)
  readonly property bool compact: cellWidth < Commons.Style.space(65)
  readonly property bool hasProfile: latest !== null && latest.groups.some(function(group) {
    return group.sensors.some(function(row) { return row.method === "hwinfo_profile" })
  })
  readonly property string collectorPath: {
    var url = Qt.resolvedUrl("collector.py").toString()
    return url.startsWith("file:///") ? decodeURIComponent(url.slice(7)) : ""
  }

  padding: Commons.Style.space(14)
  contentWidth: fittedContentWidth(Commons.Style.space(678))
  contentHeight: fittedContentHeight(loadedContentHeight)
  focusTarget: loadedContent

  function updateTable() {
    Model.sync(telemetry, Model.table(latest, stats, collapsed, sensorView, failure !== ""))
  }

  function acceptSample(line) {
    if (!open || failure) return
    var data = Model.snapshot(line)
    if (!data) return
    watchdog.restart()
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
      stats = Object.create(null)
      tick = 0
      updateTable()
      watchdog.restart()
    } else {
      watchdog.stop()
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

  component Label: Text {
    textFormat: Text.PlainText
    color: root.fg
    font.family: Commons.Style.font.family
    font.pixelSize: Commons.Style.font.body
    elide: Text.ElideRight
    verticalAlignment: Text.AlignVCenter
  }

  component ViewButton: Ui.Button {
    required property string viewKey
    text: strings.t(viewKey)
    foreground: root.fg
    focusable: true
    selected: root.sensorView === viewKey
    Accessible.role: Accessible.PageTab
    Accessible.name: text
    Accessible.selected: selected
    Accessible.onPressAction: clicked()
    onClicked: root.selectView(viewKey)
  }

  content: Ui.PanelKeyCatcher {
    id: pane
    anchors.fill: parent
    implicitHeight: layout.implicitHeight

    function scrollToStart() {
      list.currentIndex = -1
      list.positionViewAtBeginning()
    }
    function stepGroup(direction) {
      var index = list.currentIndex
      if (index < 0 && direction < 0) index = telemetry.count
      for (var i = index + direction; i >= 0 && i < telemetry.count; i += direction) {
        if (!telemetry.get(i).isGroup) continue
        list.currentIndex = i
        list.positionViewAtIndex(i, ListView.Contain)
        return
      }
    }
    function focusGroups() {
      if (!telemetry.count) return
      list.forceActiveFocus(Qt.ShortcutFocusReason)
      if (list.currentIndex < 0) pane.stepGroup(1)
    }
    onCloseRequested: root.close()
    onMoveRequested: function(dx, dy) {
      if (!dy) return
      if (list.activeFocus) pane.stepGroup(dy)
      else list.contentY = Math.max(0, Math.min(list.contentY + dy * root.rowHeight, list.contentHeight - list.height))
    }
    onTabRequested: function(direction) {
      var targets = [electrical, temperature, allSensors, reset].filter(function(button) { return button.enabled })
      if (telemetry.count) targets.push(list)
      var index = targets.findIndex(function(target) { return target.activeFocus })
      var next = index < 0 ? (direction > 0 ? 0 : targets.length - 1)
                           : (index + direction + targets.length) % targets.length
      targets[next].forceActiveFocus(Qt.TabFocusReason)
      if (targets[next] === list && list.currentIndex < 0) pane.stepGroup(1)
    }
    onActivateRequested: {
      var button = [electrical, temperature, allSensors].find(function(item) { return item.activeFocus })
      if (button) button.clicked()
      else if (reset.activeFocus) root.resetStats()
      else if (list.activeFocus && list.currentIndex >= 0) {
        var item = telemetry.get(list.currentIndex)
        if (item && item.isGroup) root.fold(item.groupId)
      }
    }
    onTextKey: function(text, modifiers) {
      if (modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)) return
      if (text === "1") root.selectView("electrical")
      else if (text === "2") root.selectView("temperature")
      else if (text === "3") root.selectView("all")
      else if (text.toLowerCase() === "r") root.resetStats()
      else if (text.toLowerCase() === "g") pane.focusGroups()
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
          text: strings.t("subtitle")
          Layout.fillWidth: true
          color: root.muted
          font.pixelSize: Commons.Style.font.caption
        }
      }

      GridLayout {
        id: toolbar
        Layout.fillWidth: true
        columnSpacing: Commons.Style.space(4)
        rowSpacing: Commons.Style.space(4)
        columns: width >= viewButtons.implicitWidth + columnSpacing + reset.implicitWidth ? 2 : 1

        RowLayout {
          id: viewButtons
          Layout.fillWidth: true
          spacing: toolbar.columnSpacing
          ViewButton {
            id: electrical
            viewKey: "electrical"
            KeyNavigation.tab: temperature
            KeyNavigation.backtab: telemetry.count ? list : (reset.enabled ? reset : allSensors)
          }
          ViewButton {
            id: temperature
            viewKey: "temperature"
            KeyNavigation.tab: allSensors
          }
          ViewButton {
            id: allSensors
            viewKey: "all"
            KeyNavigation.tab: reset.enabled ? reset : (telemetry.count ? list : electrical)
          }
          Item { Layout.fillWidth: true }
        }

        Ui.Button {
          id: reset
          Layout.alignment: Qt.AlignRight | Qt.AlignVCenter
          text: strings.t("reset")
          tooltipText: strings.t("resetTip")
          foreground: root.fg
          focusable: true
          enabled: root.latest !== null && !root.failure
          opacity: enabled ? 1 : 0.5
          bordered: true
          KeyNavigation.tab: telemetry.count ? list : electrical
          onClicked: root.resetStats()
        }
      }

      Rectangle {
        Layout.fillWidth: true
        Layout.preferredHeight: Math.max(Commons.Style.space(26), Commons.Style.font.caption + 8)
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

      Item {
        Layout.fillWidth: true
        Layout.fillHeight: true
        // Rows all have the same height. Size to their full count rather than
        // the ListView's current viewport so only overflow needs scrolling.
        Layout.preferredHeight: telemetry.count > 0 ? telemetry.count * root.rowHeight
          : Math.max(root.rowHeight * 2, emptyState.implicitHeight + Commons.Style.space(16))

        ListView {
          id: list
          anchors.fill: parent
          clip: true
          model: telemetry
          reuseItems: true
          keyNavigationEnabled: false
          activeFocusOnTab: telemetry.count > 0
          KeyNavigation.tab: electrical
          KeyNavigation.backtab: reset.enabled ? reset : allSensors
          currentIndex: -1
          boundsBehavior: Flickable.StopAtBounds
          onActiveFocusChanged: if (activeFocus && currentIndex < 0) pane.stepGroup(1)
          Controls.ScrollBar.vertical: Controls.ScrollBar {
            policy: Controls.ScrollBar.AsNeeded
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
            required property real reading
            required property int rawMv
            required property int profileScale
            required property real lo
            required property real hi
            required property real mean

            width: ListView.view ? ListView.view.width : 0
            height: root.rowHeight
            readonly property bool groupFocused: isGroup && list.activeFocus && index === list.currentIndex
            readonly property bool profiled: method === "hwinfo_profile"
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
              : [strings.t("methods." + method), status ? strings.t("status." + status) : "",
                 profileInput, detail].filter(Boolean).join(" · ")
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
                  text: entry.title
                  font.bold: entry.isGroup
                }
                Label {
                  Layout.fillWidth: true
                  text: entry.isGroup ? entry.detail : entry.profiled ? [
                    strings.t(entry.status ? "status." + entry.status : (root.compact ? "profileCompact" : "methods.hwinfo_profile")),
                    entry.profileInput
                  ].filter(Boolean).join(" · ") : [
                    entry.status ? strings.t("status." + (root.compact && entry.status === "sampler_unavailable"
                      ? "sampler_unavailable_short" : entry.status)) : strings.t("methods." + entry.method),
                    root.compact ? entry.unit : (entry.method === "firmware" ? "gpu_metrics" : entry.detail)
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
                    ? entry.formatValue([entry.reading, entry.lo, entry.hi, entry.mean][index], root.compact) : "—"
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
          visible: telemetry.count === 0
          text: strings.t(root.failure || (!root.latest ? "waiting" : root.sensorView === "all" ? "empty"
            : root.sensorView === "temperature" ? "emptyTemperature" : "emptyElectrical"))
        }
      }

      ColumnLayout {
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
          text: strings.t("sessionNote")
          wrapMode: Text.WordWrap
          color: root.muted
          font.pixelSize: Commons.Style.font.caption
        }
        Label {
          Layout.fillWidth: true
          visible: root.sensorView !== "temperature"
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
