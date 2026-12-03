import QtQuick
import QtQuick.Controls
import ".."
import "format.js" as Fmt

// Discovery per bucket: distinct artists played (neutral grey) with the artists new to the whole
// stored history overlaid (orange). Rounded tops, three gridlines, a peak label, legend, tooltips.
Item {
    id: chart
    property var points: []             // [{t, artists, new}]
    property var peak: null             // the point with the most new artists, or null
    property string bucket: "day"

    readonly property int n: points.length
    readonly property real maxCount: {
        var m = 0
        for (var i = 0; i < n; i++)
            m = Math.max(m, points[i].artists)
        return m
    }
    readonly property real step: Fmt.niceStep(maxCount / 3)
    readonly property real yMax: Math.max(1, step * 3)
    readonly property real x0: 40
    readonly property real x1: width - 4
    readonly property real y0: legend.height + 22
    readonly property real y1: height - 22
    readonly property real slot: n > 0 ? (x1 - x0) / n : 0
    readonly property real barWidth: Math.max(1, slot - Math.max(1, Math.min(4, slot * 0.3)))
    readonly property real cap: Math.min(4, barWidth / 2)
    readonly property bool empty: maxCount <= 0
    readonly property var tickModel: {
        var idx = Fmt.ticks(points.length), out = []
        for (var i = 0; i < idx.length; i++)
            out.push({x: bx(idx[i]) + barWidth / 2, text: Fmt.tick(points[idx[i]].t, bucket)})
        return out
    }
    // The peak's bar, found in the current points: {index, artists} (index -1: none).
    readonly property var peakBar: {
        for (var i = 0; peak && i < points.length; i++)
            if (points[i].t === peak.t)
                return {index: i, artists: points[i].artists}
        return {index: -1, artists: 0}
    }
    readonly property int peakIndex: peakBar.index
    property int hoverIndex: -1
    onPointsChanged: hoverIndex = -1

    function bx(i) { return x0 + i * slot + (slot - barWidth) / 2 }
    function py(v) { return y1 - (y1 - y0) * v / yMax }

    // A bar with rounded top corners (a rounded rectangle whose bottom corners are squared off).
    component Bar: Item {
        property real value: 0
        property color color
        visible: value > 0
        y: chart.py(value)
        width: chart.barWidth
        height: chart.y1 - y
        Rectangle {
            anchors.fill: parent
            radius: Math.min(chart.cap, parent.height / 2)
            color: parent.color
        }
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: Math.min(parent.height / 2, chart.cap)
            color: parent.color
        }
    }

    Row {
        id: legend
        objectName: "discoveryLegend"
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: 14
        Repeater {
            model: [{name: "Artists played", color: Theme.discoveryAll}, {name: "New to you", color: Theme.discoveryNew}]
            Row {
                required property var modelData
                spacing: 6
                Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    width: 10
                    height: 10
                    radius: 3
                    color: parent.modelData.color
                }
                Label {
                    text: parent.modelData.name
                    font.pixelSize: 12
                    color: Theme.text
                }
            }
        }
    }

    Repeater {
        model: chart.empty ? 0 : 3
        Item {
            required property int index
            readonly property real value: chart.step * (index + 1)
            Rectangle {
                x: chart.x0
                y: Math.round(chart.py(parent.value))
                width: chart.x1 - chart.x0
                height: 1
                color: Theme.border
                opacity: 0.7
            }
            Label {
                width: chart.x0 - 8
                y: chart.py(parent.value) - height / 2
                horizontalAlignment: Text.AlignRight
                text: Fmt.short(parent.value)
                font.pixelSize: 11
                color: Theme.dim
            }
        }
    }
    Rectangle {
        x: chart.x0
        y: Math.round(chart.y1)
        width: chart.x1 - chart.x0
        height: 1
        color: Theme.border
    }

    Repeater {
        objectName: "discoveryBars"
        model: chart.points
        Item {
            required property int index
            required property var modelData
            x: chart.bx(index)
            opacity: chart.hoverIndex < 0 || chart.hoverIndex === index ? 1 : 0.55
            Bar { value: modelData.artists; color: Theme.discoveryAll }
            Bar { value: modelData["new"]; color: Theme.discoveryNew }
        }
    }

    Label {
        objectName: "discoveryPeak"
        visible: chart.peakIndex >= 0
        text: visible ? Fmt.number(chart.peak["new"]) + " new · " + Fmt.tick(chart.peak.t, chart.bucket) : ""
        x: Math.max(chart.x0, Math.min(chart.width - width, chart.bx(Math.max(0, chart.peakIndex)) + chart.barWidth / 2 - width / 2))
        y: chart.py(chart.peakBar.artists) - height - 4
        font.pixelSize: 11
        font.bold: true
        color: Theme.text
        background: Rectangle {
            color: Theme.card
            opacity: 0.85
            radius: 4
        }
        leftPadding: 3
        rightPadding: 3
    }

    Repeater {
        model: chart.tickModel
        Label {
            required property var modelData
            x: Math.max(chart.x0 - 10, Math.min(chart.width - width, modelData.x - width / 2))
            y: chart.y1 + 5
            text: modelData.text
            font.pixelSize: 11
            color: Theme.dim
        }
    }

    Label {
        objectName: "discoveryEmpty"
        visible: chart.empty
        anchors.centerIn: parent
        text: "No plays in this range."
        color: Theme.dim
    }

    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.NoButton
        onPositionChanged: mouse => {
            var i = Math.floor((mouse.x - chart.x0) / Math.max(1e-6, chart.slot))
            chart.hoverIndex = chart.empty || i < 0 || i >= chart.n ? -1 : i
        }
        onExited: chart.hoverIndex = -1
    }
    ChartTip {
        id: tip
        objectName: "discoveryTooltip"
        visible: chart.hoverIndex >= 0 && chart.hoverIndex < chart.n
        readonly property var point: visible ? chart.points[chart.hoverIndex] : ({t: 0, artists: 0, "new": 0})
        pointX: chart.bx(Math.max(0, chart.hoverIndex)) + chart.barWidth / 2
        pointY: chart.py(point.artists)
        TipText {
            text: tip.visible ? Fmt.bucketTitle(tip.point.t, chart.bucket) : ""
        }
        TipText {
            objectName: "discoveryTooltipText"
            strong: true
            text: Fmt.number(tip.point.artists) + (tip.point.artists === 1 ? " artist · " : " artists · ")
                  + Fmt.number(tip.point["new"]) + " new"
        }
    }
}
