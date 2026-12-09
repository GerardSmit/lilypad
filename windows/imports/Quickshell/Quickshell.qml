pragma Singleton
import QtQml
QtObject {
    readonly property var screens: winCompat.screens
    readonly property string shellDir: winCompat.shellDir
    function execDetached(args) { winCompat.execDetached(args) }
    function env(name) { return winCompat.env(name) }
    function toFileUrl(path) { return winCompat.toFileUrl(path) }
}
