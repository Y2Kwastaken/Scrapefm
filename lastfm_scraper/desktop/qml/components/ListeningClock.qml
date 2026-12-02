import QtQuick
import QtQuick.Controls
import ".."

// A 24-hour radial bar chart: one round-capped bar per hour (00 at the top, clockwise), growing
// outwards from radius 48 by its count. The centre shows the peak hour, or the hovered one.
Item {
    id: clock
    property var counts: []             // 24 numbers, local time

    readonly property real inner: 48
    readonly property real maxLength: 52
    readonly property real barWidth: 7
    readonly property real maxCount: {
        var m = 0
        for (var i = 0; i < counts.length; i++)
            m = Math.max(m, counts[i])
        return m
    }
    readonly property int peakHour: {
        var best = -1, m = 0
        for (var i = 0; i < counts.length; i++)
            if (counts[i] > m) { m = counts[i]; best = i }
        return best
    }
    property int hoverHour: -1
    readonly property int shownHour: hoverHour >= 0 ? hoverHour : peakHour

    function count(h) {
        return h >= 0 && h < counts.length ? counts[h] : 0
    }
    function hourText(h) {
        return (h < 10 ? "0" : "") + h + ":00"
    }

    implicitWidth: 236
    implicitHeight: 236

    // guide circles
    Repeater {
        model: [clock.inner, clock.inner + clock.maxLength]
        Rectangle {
            required property real modelData
            x: clock.width / 2 - modelData
            y: clock.height / 2 - modelData
            width: 2 * modelData
            height: 2 * modelData
            radius: modelData
            color: "transparent"
            border.width: 1
            border.color: Theme.border
            opacity: 0.8
        }
    }
    // hour labels
    Repeater {
        model: [0, 6, 12, 18]
        Label {
            required property int modelData
            readonly property real angle: modelData / 24 * 2 * Math.PI
            readonly property real r: clock.inner + clock.maxLength + 10
            x: clock.width / 2 + r * Math.sin(angle) - width / 2
            y: clock.height / 2 - r * Math.cos(angle) - height / 2
            text: (modelData < 10 ? "0" : "") + modelData
            font.pixelSize: 10
            color: Theme.dim
        }
    }
    // bars
    Repeater {
        objectName: "clockBars"
        model: 24
        Item {
            required property int index
            readonly property real length: clock.maxCount > 0 ? clock.maxLength * clock.count(index) / clock.maxCount : 0
            x: clock.width / 2
            y: clock.height / 2
            rotation: index * 15
            opacity: clock.hoverHour < 0 || clock.hoverHour === index ? 1 : 0.3

            Rectangle {
                visible: parent.length > 0
                x: -clock.barWidth / 2
                y: -(clock.inner + parent.length + clock.barWidth / 2)
                width: clock.barWidth
                height: parent.length + clock.barWidth
                radius: clock.barWidth / 2
                color: Theme.accent
            }
        }
    }
    // centre
    Column {
        anchors.centerIn: parent
        spacing: 0
        Label {
            objectName: "clockHour"
            anchors.horizontalCenter: parent.horizontalCenter
            text: clock.shownHour >= 0 ? clock.hourText(clock.shownHour) : "–"
            font.pixelSize: 20
            font.bold: true
            color: Theme.text
        }
        Label {
            objectName: "clockCount"
            anchors.horizontalCenter: parent.horizontalCenter
            readonly property int plays: clock.count(clock.shownHour)
            text: clock.shownHour < 0 ? "no plays"
                  : (clock.hoverHour >= 0 ? "" : "peak · ") + Number(plays).toLocaleString(Qt.locale(), "f", 0)
                    + (plays === 1 ? " play" : " plays")
            width: 2 * clock.inner - 12         // inside the inner guide circle
            horizontalAlignment: Text.AlignHCenter
            fontSizeMode: Text.HorizontalFit
            minimumPixelSize: 8
            font.pixelSize: 11
            color: Theme.dim
        }
    }
    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.NoButton
        onPositionChanged: mouse => {
            var dx = mouse.x - clock.width / 2, dy = mouse.y - clock.height / 2
            var r = Math.sqrt(dx * dx + dy * dy)
            if (r < clock.inner - 10 || r > clock.inner + clock.maxLength + 8) {
                clock.hoverHour = -1
                return
            }
            var angle = Math.atan2(dx, -dy)            // 0 at the top, clockwise
            if (angle < 0)
                angle += 2 * Math.PI
            clock.hoverHour = Math.round(angle / (2 * Math.PI) * 24) % 24
        }
        onExited: clock.hoverHour = -1
    }
}
