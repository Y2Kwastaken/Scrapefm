import QtQuick

// Mouse-wheel scrolling at desktop speed for a Flickable (a page, a dialog, a list): each notch
// moves the system's wheel lines (Qt.styleHints.wheelScrollLines) of `lineHeight` px at once.
// Qt Quick's own wheel scrolling moves 72 px for the first notch and ~30 px for each quick one
// after it, so a page several screens tall barely moves. Touchpads keep the Flickable's own
// smooth scrolling. Put it inside the Flickable's content (or a ListView) so it sees the wheel
// before the Flickable does.
WheelHandler {
    id: handler
    property Flickable flickable
    property real lineHeight: 40

    target: null
    acceptedDevices: PointerDevice.Mouse
    onWheel: event => {
        var f = handler.flickable
        if (!f || event.angleDelta.y === 0 || f.contentHeight <= f.height) {
            event.accepted = false
            return
        }
        var step = event.angleDelta.y / 120 * Qt.styleHints.wheelScrollLines * handler.lineHeight
        var top = f.originY
        var bottom = f.originY + f.contentHeight - f.height
        f.cancelFlick()
        f.contentY = Math.max(top, Math.min(bottom, f.contentY - step))
        event.accepted = true
    }
}
