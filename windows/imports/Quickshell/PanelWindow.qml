import QtQuick
import Quickshell.Wayland
QtObject {
    id: panel
    default property alias content: contents.data
    property var screen
    property bool visible: false
    property color color: "transparent"
    property int implicitWidth: 0
    property int implicitHeight: 0
    readonly property int width: host.width
    readonly property int height: host.height
    property Edges anchors: Edges {}
    property Margins margins: Margins {}
    property QtObject mask: null
    readonly property var inputRects: mask ? mask.rectangles() : []
    readonly property int focusPolicy: WlrLayershell.keyboardFocus
    property Window surface: Window {
        id: host
        objectName: panel.WlrLayershell.namespace
        screen: panel.screen ? Qt.application.screens[panel.screen.index] : null
        flags: Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint
        title: "Lilypad"
        color: panel.color
        width: panel.anchors.left && panel.anchors.right && panel.screen ? panel.screen.width : panel.implicitWidth
        height: panel.anchors.top && panel.anchors.bottom && panel.screen ? panel.screen.height : panel.implicitHeight
        x: panel.screen ? panel.screen.x + (panel.anchors.right && !panel.anchors.left ?
                          panel.screen.width - width - panel.margins.right : panel.margins.left) : 0
        y: panel.screen ? panel.screen.y + (panel.anchors.bottom && !panel.anchors.top ?
                          panel.screen.height - height - panel.margins.bottom : panel.margins.top) : 0
        visible: panel.visible && !!panel.screen
        onVisibleChanged: {
            if (visible) Qt.callLater(panel.syncInput)
            else winCompat.restoreFocus(host)
        }
        Item {
            id: contents
            anchors.fill: parent
            Repeater {
                model: panel.inputRects
                Rectangle {
                    required property var modelData
                    z: -100
                    x: modelData.x; y: modelData.y
                    width: modelData.width; height: modelData.height
                    color: Qt.rgba(0, 0, 0, 0.004)
                }
            }
        }
    }
    function syncInput() {
        if (host.visible) winCompat.syncInput(host, !!mask, inputRects, focusPolicy)
    }
    onFocusPolicyChanged: if (host) Qt.callLater(syncInput)
    onInputRectsChanged: if (host) Qt.callLater(syncInput)
    property Timer cursorPoll: Timer {
        running: panel.visible && !!panel.mask
        interval: 16
        repeat: true
        onTriggered: panel.syncInput()
    }
}
