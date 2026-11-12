pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Effects
import Quickshell.Widgets
import "." as Capture
import ".." as Shell

// The floating annotation toolbar. Fills its window; only the bar and its colour
// strip take input. The host wires it up (tool, colour, undo) and places it:
// bottom centre unless barX/barY say otherwise. With movable set (live mode), the
// bar can be dragged by its card; it then stays where it was dropped, on this
// window, until the toolbar closes.
//   image   screenshot picker: Select (picks the region, takes the shot) and drawing
//           tools on the frozen screen
//   record  recording picker: the same without pixelate (the screen keeps moving)
//   live    over a recording: Pointer (drawing off, click-through) instead of Select,
//           plus clear and fade-out, and the recording's elapsed time and stop
//           instead of cancel
// Glass in daylight: a backdrop (the frozen screen) blurred in here, or with no
// backdrop the compositor's blur behind the window (the host sets blurRegion).
Item {
  id: root

  property Item backdrop: null     // what the glass blurs, when it's in this window
  property bool opened: false
  property bool swatchesOpen: false
  property string mode: "image"
  property string tool: ""
  property color color: "white"
  property bool canUndo: false
  property bool fading: false
  property bool recording: false
  property double recordingSince: 0
  property real barX: -1
  property real barY: -1
  property bool swatchesBelow: false
  property bool movable: false
  property bool dragging: false
  property var shadows: Shell.PanelStyle.controlShadows
  readonly property Item barItem: bar
  readonly property Item swatchItem: swatches
  readonly property bool swatchesShown: swatches.visible

  signal toolPicked(string name)
  signal colorPicked(int index)
  signal undoClicked
  signal clearClicked
  signal fadeClicked
  signal stopClicked
  signal cancel

  readonly property int margin: 8
  readonly property int bottomGap: 28
  readonly property var tools: [
    mode === "live" ? { id: "", icon: "pointer" } : { id: "", icon: "select" },
    { id: "pen", icon: "pen" },
    { id: "arrow", icon: "arrow" },
    { id: "line", icon: "line" },
    { id: "rect", icon: "rect" },
    { id: "text", icon: "text" },
    { id: "marker", icon: "marker" }
  ].concat(mode === "image" ? [{ id: "pixelate", icon: "pixelate" }] : [])

  onOpenedChanged: if (!opened) {
    swatchesOpen = false;
    moved = false;
    dragging = false;
  }

  // Where the bar was dropped, once it has been dragged (clamped to the window
  // in bar.x/bar.y, so it stays on screen when the bar gets wider).
  property bool moved: false
  property real movedX: 0
  property real movedY: 0

  // Live mode's recording clock: m:ss, h:mm:ss from an hour on.
  property double now: 0
  readonly property string elapsed: {
    const s = recording ? Math.max(0, Math.floor((now - recordingSince) / 1000)) : 0;
    const pad = n => (n < 10 ? "0" : "") + n;
    const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
    return h > 0 ? h + ":" + pad(m) + ":" + pad(s % 60) : m + ":" + pad(s % 60);
  }
  Timer {
    running: root.opened && root.mode === "live" && root.recording
    interval: 1000
    repeat: true
    triggeredOnStart: true
    onTriggered: root.now = Date.now()
  }

  Shell.PopoverFade { target: bar; opened: root.opened; fadeOut: false }
  Shell.PopoverFade { target: swatches; opened: root.opened && root.swatchesOpen; fadeOut: false }

  Glass {
    id: bar
    visible: opacity > 0
    opacity: 0
    width: row.implicitWidth + 12
    height: 44
    movable: root.movable
    x: root.moved ? Math.max(root.margin, Math.min(root.width - width - root.margin, root.movedX))
        : root.barX >= 0 ? root.barX : Math.round((root.width - width) / 2)
    y: root.moved ? Math.max(root.margin, Math.min(root.height - height - root.margin, root.movedY))
        : root.barY >= 0 ? root.barY : root.height - height - root.bottomGap

    Row {
      id: row
      anchors.centerIn: parent
      spacing: 2

      Repeater {
        model: root.tools
        delegate: Button {
          required property var modelData
          icon: modelData.icon
          selected: root.tool === modelData.id
          onClicked: root.toolPicked(modelData.id)
        }
      }

      Divider {}

      Button {
        id: colorButton
        selected: root.swatchesOpen
        onClicked: root.swatchesOpen = !root.swatchesOpen
        Rectangle {
          anchors.centerIn: parent
          width: 16
          height: 16
          radius: 8
          color: root.color
          border { width: 1; color: Qt.rgba(1, 1, 1, 0.35) }
        }
      }

      Button {
        icon: "undo"
        enabled: root.canUndo
        onClicked: root.undoClicked()
      }

      Button {
        visible: root.mode === "live"
        icon: "clear"
        onClicked: root.clearClicked()
      }

      Button {
        visible: root.mode === "live"
        icon: "fade"
        selected: root.fading
        onClicked: root.fadeClicked()
      }

      Divider {}

      // Sized to the widest string of the current shape, so the bar (and the
      // overlay's placement and input mask) only moves when the shape grows.
      Text {
        id: clock
        visible: root.mode === "live"
        width: Math.ceil(elapsedMetrics.width) + 8
        height: 32
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        text: root.elapsed
        color: "white"
        opacity: 0.8
        font.family: Shell.PanelStyle.fontFamily
        font.pixelSize: 13
        font.features: { "tnum": 1 }
        TextMetrics {
          id: elapsedMetrics
          font: clock.font
          text: root.elapsed.replace(/[0-9]/g, "0")
        }
      }

      Button {
        visible: root.mode === "live"
        icon: "stop"
        enabled: root.recording
        onClicked: root.stopClicked()
      }

      Button {
        visible: root.mode !== "live"
        iconSource: Qt.resolvedUrl("../assets/close.svg")
        onClicked: root.cancel()
      }
    }
  }

  // Colour strip, above the bar (or below it). A dragged bar keeps it above if
  // it fits there.
  Glass {
    id: swatches
    visible: opacity > 0
    opacity: 0
    width: swatchRow.implicitWidth + 12
    height: 40
    x: Math.max(root.margin, Math.min(root.width - width - root.margin,
                                      bar.x + row.x + colorButton.x + colorButton.width / 2 - width / 2))
    y: (root.moved ? bar.y - 6 - height < root.margin : root.swatchesBelow)
        ? bar.y + bar.height + 6 : bar.y - 6 - height

    Row {
      id: swatchRow
      anchors.centerIn: parent
      spacing: 2
      Repeater {
        model: Capture.State.palette
        delegate: Item {
          id: swatch
          required property color modelData
          required property int index
          width: 28
          height: 28
          Rectangle {
            anchors.fill: parent
            radius: 9
            color: swatchMouse.pressed ? Shell.PanelStyle.controlPressed
                : swatchMouse.containsMouse ? Shell.PanelStyle.controlHover : "transparent"
            Behavior on color { ColorAnimation { duration: 120; easing.type: Easing.OutCubic } }
          }
          Rectangle {
            anchors.centerIn: parent
            width: 16
            height: 16
            radius: 8
            color: swatch.modelData
            border { width: 1; color: Qt.rgba(1, 1, 1, 0.35) }
          }
          // Ring around the colour in use.
          Rectangle {
            anchors.centerIn: parent
            width: 22
            height: 22
            radius: 11
            color: "transparent"
            border { width: 1.5; color: "white" }
            visible: Qt.colorEqual(root.color, swatch.modelData)
          }
          MouseArea {
            id: swatchMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: {
              root.colorPicked(swatch.index);
              root.swatchesOpen = false;
            }
          }
        }
      }
    }
  }

  component Glass: Item {
    id: glass
    default property alias content: inner.data
    property bool movable: false

    Shell.Shadow {
      anchors.fill: parent
      cornerRadius: Shell.PanelStyle.radius
      shadows: root.shadows
    }
    ClippingRectangle {
      anchors.fill: parent
      radius: Shell.PanelStyle.radius
      color: "transparent"
      visible: root.backdrop !== null
      ShaderEffectSource {
        id: behind
        anchors.fill: parent
        visible: false
        sourceItem: root.backdrop
        sourceRect: Qt.rect(glass.x, glass.y, glass.width, glass.height)
      }
      MultiEffect {
        anchors.fill: parent
        source: behind
        autoPaddingEnabled: false
        blurEnabled: true
        blur: 1
        blurMax: 48
      }
    }
    Rectangle {
      anchors.fill: parent
      radius: Shell.PanelStyle.radius
      color: Shell.PanelStyle.cardFill
      border { width: 1; color: Shell.PanelStyle.outline }
      antialiasing: true
    }
    Item {
      id: inner
      anchors.fill: parent
    }
    // Swallow clicks on the card itself so they never reach the picker below.
    MouseArea {
      anchors.fill: parent
      z: -1
      acceptedButtons: Qt.AllButtons
    }
    // A movable card drags the bar instead. Positions are mapped into the toolbar,
    // not read off the card, which moves under the pointer.
    MouseArea {
      id: grip
      anchors.fill: parent
      z: -1
      visible: glass.movable
      cursorShape: grip.pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
      property point grab
      onPressed: mouse => {
        const p = grip.mapToItem(root, mouse.x, mouse.y);
        grip.grab = Qt.point(p.x - glass.x, p.y - glass.y);
        root.dragging = true;
      }
      onPositionChanged: mouse => {
        const p = grip.mapToItem(root, mouse.x, mouse.y);
        root.swatchesOpen = false;
        root.movedX = p.x - grip.grab.x;
        root.movedY = p.y - grip.grab.y;
        root.moved = true;
      }
      onReleased: root.dragging = false
      onCanceled: root.dragging = false
    }
  }

  component Divider: Item {
    width: 9
    height: 32
    Rectangle {
      anchors.centerIn: parent
      width: 1
      height: 18
      color: Shell.PanelStyle.outline
    }
  }

  component Button: Item {
    id: button
    property string icon: ""
    property url iconSource: icon ? Qt.resolvedUrl("../assets/capture/" + icon + ".svg") : ""
    property bool selected: false
    signal clicked
    width: 32
    height: 32
    opacity: enabled ? 1 : 0.35
    Rectangle {
      anchors.fill: parent
      radius: 10
      color: button.selected || mouse.pressed ? Shell.PanelStyle.controlPressed
          : mouse.containsMouse ? Shell.PanelStyle.controlHover : "transparent"
      Behavior on color { ColorAnimation { duration: 120; easing.type: Easing.OutCubic } }
    }
    Image {
      anchors.centerIn: parent
      visible: button.iconSource != ""
      width: 16
      height: 16
      source: button.iconSource
      sourceSize: Qt.size(32, 32)
      opacity: button.selected || mouse.containsMouse ? 1 : 0.6
      Behavior on opacity { Shell.HoverAnimation {} }
    }
    MouseArea {
      id: mouse
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onClicked: button.clicked()
    }
  }
}
