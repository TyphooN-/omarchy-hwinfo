import QtQuick
import qs.Commons as Commons
import qs.Ui as Ui

Ui.BarWidget {
  id: root
  moduleName: "typhoon.hwinfo"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  readonly property bool opened: panelLoader.item ? panelLoader.item.open : false
  readonly property real openPanelIndicatorWidth: button.implicitWidth

  function open(payloadJson) {
    if (panelLoader.item) panelLoader.item.open = true
  }

  function close() {
    if (panelLoader.item) panelLoader.item.open = false
  }

  function closeForPopoutSwitch() {
    if (!panelLoader.item) return
    panelLoader.item.popoutSwitchClosing = true
    close()
    Qt.callLater(function() {
      if (panelLoader.item) panelLoader.item.popoutSwitchClosing = false
    })
  }

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  Ui.WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: "󰍛"
    tooltipText: strings.t("tooltip")
    pressFeedbackButtons: Qt.LeftButton
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.LeftButton) root.opened ? root.close() : root.open()
    }
  }

  Loader {
    id: panelLoader
    active: root.bar !== null
    sourceComponent: SensorPanel {
      anchorItem: button
      bar: root.bar
      owner: root
    }
  }
}
