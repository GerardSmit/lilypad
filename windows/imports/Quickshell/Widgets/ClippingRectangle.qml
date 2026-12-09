import QtQuick
import QtQuick.Effects
Rectangle {
    id: shape
    default property alias content: layerContent.data
    Item {
        id: layerContent
        anchors.fill: parent
        layer.enabled: shape.radius > 0
        layer.effect: MultiEffect { maskEnabled: true; maskSource: roundedMask }
    }
    Rectangle {
        id: roundedMask
        anchors.fill: parent
        radius: shape.radius
        layer.enabled: true
        visible: false
    }
}
