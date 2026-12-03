import QtQuick
import QtQuick.Controls
import ".."
import "format.js" as Fmt

// Weekly rhythm: 7 rows (Monday first) x 24 local hours, one accent dot per cell with radius
// 2 + 11·√(c/max) and opacity 0.45 + 0.55·c/max. Faint row lines, hour labels every 3 h, and a
// hover tooltip "Tue 21:00 · 45 plays".
Item {
    id: card
    property var counts: []             // 168: Monday 00:00 .. Sunday 23:00

    readonly property var days: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    readonly property real maxCount: Math.max(0, Math.max.apply(null, counts.concat([0])))
    readonly property real labelWidth: 36
    readonly property real cellW: (width - labelWidth) / 24
    readonly property real cellH: (height - 20) / 7
    property int hoverCell: -1
    onCountsChanged: hoverCell = -1

    function cx(h) { return labelWidth + (h + 0.5) * cellW }
    function cy(d) { return (d + 0.5) * cellH }
    function radius(c) { return maxCount > 0 && c > 0 ? 2 + 11 * Math.sqrt(c / maxCount) : 0 }

    implicitHeight: 7 * 28 + 20

    Repeater {
        model: 7
        Item {
            required property int index
            Rectangle {
                x: card.labelWidth
                y: Math.round(card.cy(index))
                width: card.width - card.labelWidth
                height: 1
                color: Theme.border
                opacity: 0.5
            }
            Label {
                x: 0
                y: card.cy(index) - height / 2
                text: card.days[index]
                font.pixelSize: 11
                color: Theme.dim
            }
        }
    }
    Repeater {
        model: [0, 3, 6, 9, 12, 15, 18, 21]
        Label {
            required property int modelData
            x: card.cx(modelData) - width / 2
            y: card.height - height
            text: (modelData < 10 ? "0" : "") + modelData
            font.pixelSize: 10
            color: Theme.dim
        }
    }
    Repeater {
        objectName: "punchDots"
        model: card.counts
        Rectangle {
            required property int index
            required property int modelData
            readonly property int count: modelData
            readonly property real r: card.radius(count)
            visible: r > 0
            x: card.cx(index % 24) - r
            y: card.cy(Math.floor(index / 24)) - r
            width: 2 * r
            height: 2 * r
            radius: r
            color: Theme.accent
            opacity: card.maxCount > 0 ? 0.45 + 0.55 * count / card.maxCount : 0
            border.width: card.hoverCell === index ? 2 : 0
            border.color: Theme.text
        }
    }
    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.NoButton
        onPositionChanged: mouse => {
            var h = Math.floor((mouse.x - card.labelWidth) / card.cellW), d = Math.floor(mouse.y / card.cellH)
            card.hoverCell = h >= 0 && h < 24 && d >= 0 && d < 7 && card.counts.length === 168 ? d * 24 + h : -1
        }
        onExited: card.hoverCell = -1
    }
    ChartTip {
        id: tip
        objectName: "punchTooltip"
        visible: card.hoverCell >= 0 && card.hoverCell < card.counts.length
        pointX: card.cx(Math.max(0, card.hoverCell) % 24)
        pointY: card.cy(Math.floor(Math.max(0, card.hoverCell) / 24))
        TipText {
            objectName: "punchTooltipText"
            strong: true
            text: tip.visible ? card.days[Math.floor(card.hoverCell / 24)] + " " + Fmt.hour(card.hoverCell % 24)
                                + " · " + Fmt.plays(card.counts[card.hoverCell]) : ""
        }
    }
}
