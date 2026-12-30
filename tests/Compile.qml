import QtQuick
import Quickshell

ShellRoot {
  Component.onCompleted: {
    const path = Quickshell.env("HWINFO_WIDGET_URL")
    const component = Qt.createComponent(path)
    if (component.status !== Component.Ready)
      console.error("HWINFO_COMPILE_ERROR: " + component.errorString().split("\n").join(" | "))
    else {
      const widget = component.createObject(null)
      if (widget) {
        console.log("HWINFO_COMPILE_OK")
        widget.destroy()
      } else {
        console.error("HWINFO_COMPILE_ERROR: failed to create the widget")
      }
    }
    Qt.callLater(Qt.quit)
  }
}
