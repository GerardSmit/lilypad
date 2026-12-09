import QtQml
QtObject {
    id: view
    property string path: ""
    property bool watchChanges: false
    property bool printErrors: true
    signal loaded()
    signal fileChanged()
    property string stamp: ""
    property string contents: ""
    function text() { return contents }
    function reload() {
        stamp = winCompat.fileStamp(path)
        if (!stamp) { contents = ""; return }
        contents = winCompat.readText(path)
        loaded()
    }
    onPathChanged: Qt.callLater(reload)
    property Timer timer: Timer {
        running: view.watchChanges && view.path.length > 0
        repeat: true
        interval: 360
        onTriggered: if (winCompat.fileStamp(view.path) !== view.stamp) view.fileChanged()
    }
}
