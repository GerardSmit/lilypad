//@ pragma Env QSG_RENDER_LOOP = threaded
import QtQuick
import Quickshell
import "capture" as Capture

// One toast, region picker and drawing overlay per monitor. bin/lilypad starts this on demand.
ShellRoot {
  Variants {
    model: Quickshell.screens
    delegate: Scope {
      id: monitor
      required property var modelData
      Capture.Toast { screen: monitor.modelData; outputName: monitor.modelData.name }
      LazyLoader {
        id: picker
        active: true
        property QtObject boundWindow: null
        function hold(window) {
          ++Capture.State.boundPickers;
          boundWindow = window;
        }
        onBoundWindowChanged: if (!boundWindow) release()
        function release() {
          --Capture.State.boundPickers;
          Qt.callLater(() => active = true);
        }
        Component.onDestruction: if (boundWindow) --Capture.State.boundPickers
        Capture.Selector {
          screen: monitor.modelData
          outputName: monitor.modelData.name
          onBound: window => picker.hold(window)
          onSpent: picker.active = false
        }
      }
      Capture.Overlay { screen: monitor.modelData; outputName: monitor.modelData.name }
    }
  }
}
