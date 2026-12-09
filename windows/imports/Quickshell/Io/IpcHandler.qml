import QtQml
QtObject {
    id: handler
    property string target: ""
    Component.onCompleted: winCompat.setIpc(handler)
}
