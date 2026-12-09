import QtQml
QtObject {
    property real x: 0
    property real y: 0
    property real width: 0
    property real height: 0
    property real radius: 0
    default property list<QtObject> regions
    function rectangles() {
        let list = []
        if (width > 0 && height > 0) list.push(Qt.rect(x, y, width, height))
        for (const child of regions) list = list.concat(child.rectangles())
        return list
    }
}
