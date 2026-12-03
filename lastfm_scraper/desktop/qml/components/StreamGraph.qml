import QtQuick
import QtQuick.Controls
import QtQuick.Shapes
import ".."
import "curves.js" as Curves
import "format.js" as Fmt

// A silhouette streamgraph: the top artists' plays per bucket stacked around a centre line, each a
// smooth Catmull-Rom band in Theme.series order with a 1.5 px card-coloured seam. Legend top right,
// five date ticks, and a hover line with a tooltip (date, the top-five total, each artist's count).
Item {
    id: chart
    property var points: []             // [{t: epoch ms, counts: [per artist]}]
    property var artists: []            // [{name, plays}], the series order
    property string bucket: "day"

    readonly property int n: points.length
    readonly property int k: artists.length
    readonly property real x0: 10
    readonly property real x1: width - 10
    readonly property real y0: legend.height + 12
    readonly property real y1: height - 24
    readonly property real mid: (y0 + y1) / 2
    readonly property bool empty: k === 0 || n === 0
    property int hoverIndex: -1
    onPointsChanged: hoverIndex = -1

    function px(i) {
        return n <= 1 ? (x0 + x1) / 2 : x0 + (x1 - x0) * i / (n - 1)
    }
    // Everything drawn, computed in one binding from the inputs (no stale intermediate values):
    // per-point totals, and one closed band per artist between its two stacked boundaries.
    readonly property var geometry: {
        var pts = points, m = pts.length, layers = artists.length
        var left = 10, right = width - 10, top = legend.height + 12, bottom = height - 24
        var totals = [], i, b
        for (i = 0; i < m; i++) {
            var sum = 0
            for (b = 0; b < layers; b++)
                sum += pts[i].counts[b] || 0
            totals.push(sum)
        }
        var out = {totals: totals, paths: []}
        if (m === 0 || layers === 0 || right <= left)
            return out
        var scale = (bottom - top) / Math.max(1, Math.max.apply(null, totals))
        var centre = (top + bottom) / 2
        var xs = m === 1 ? [left, right] : []
        for (i = 0; m > 1 && i < m; i++)
            xs.push(left + (right - left) * i / (m - 1))
        var bounds = []
        for (b = 0; b <= layers; b++)
            bounds.push([])
        for (i = 0; i < xs.length; i++) {
            var j = Math.min(i, m - 1)
            var y = centre - totals[j] * scale / 2
            bounds[0].push(y)
            for (b = 0; b < layers; b++) {
                y += (pts[j].counts[b] || 0) * scale
                bounds[b + 1].push(y)
            }
        }
        for (b = 0; b < layers; b++)
            out.paths.push(Curves.band(xs, bounds[b], bounds[b + 1]))
        return out
    }
    readonly property var tickModel: {
        var idx = Fmt.ticks(points.length), out = []
        for (var i = 0; i < idx.length; i++)
            out.push({x: px(idx[i]), text: Fmt.tick(points[idx[i]].t, bucket)})
        return out
    }

    // ---- legend (top right)
    Row {
        id: legend
        objectName: "streamLegend"
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: 14
        Repeater {
            model: chart.artists
            Row {
                required property int index
                required property var modelData
                spacing: 6
                Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    width: 10
                    height: 10
                    radius: 3
                    color: Theme.series[index]
                }
                Label {
                    text: modelData.name
                    font.pixelSize: 12
                    color: Theme.text
                    elide: Text.ElideRight
                    width: Math.min(implicitWidth, Math.max(40, chart.width / Math.max(1, chart.k) - 30))
                }
            }
        }
    }

    // ---- centre line and bands
    Rectangle {
        x: chart.x0
        y: Math.round(chart.mid)
        width: chart.x1 - chart.x0
        height: 1
        color: Theme.border
        visible: chart.empty
    }
    Repeater {
        objectName: "streamLayers"
        model: chart.geometry.paths
        Shape {
            required property int index
            required property string modelData
            anchors.fill: parent
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeWidth: 1.5
                strokeColor: Theme.card
                fillColor: Theme.series[index]
                joinStyle: ShapePath.RoundJoin
                PathSvg { path: modelData }
            }
        }
    }

    // ---- date ticks
    Repeater {
        model: chart.tickModel
        Label {
            required property var modelData
            x: Math.max(0, Math.min(chart.width - width, modelData.x - width / 2))
            y: chart.y1 + 6
            text: modelData.text
            font.pixelSize: 11
            color: Theme.dim
        }
    }

    Label {
        objectName: "streamEmpty"
        visible: chart.empty
        anchors.centerIn: parent
        text: "No plays in this range."
        color: Theme.dim
    }

    // ---- hover
    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.NoButton
        onPositionChanged: mouse => {
            if (chart.empty) {
                chart.hoverIndex = -1
                return
            }
            var f = chart.n <= 1 ? 0 : (mouse.x - chart.x0) / (chart.x1 - chart.x0) * (chart.n - 1)
            chart.hoverIndex = Math.max(0, Math.min(chart.n - 1, Math.round(f)))
        }
        onExited: chart.hoverIndex = -1
    }
    Rectangle {
        visible: tip.visible
        x: Math.round(tip.pointX)
        y: chart.y0
        width: 1
        height: chart.y1 - chart.y0
        color: Theme.text
        opacity: 0.55
    }
    ChartTip {
        id: tip
        objectName: "streamTooltip"
        visible: chart.hoverIndex >= 0 && chart.hoverIndex < chart.n && !chart.empty
        readonly property var point: visible ? chart.points[chart.hoverIndex] : ({t: 0, counts: []})
        pointX: chart.px(Math.max(0, chart.hoverIndex))
        pointY: chart.mid

        TipText {
            text: tip.visible ? Fmt.bucketTitle(tip.point.t, chart.bucket) : ""
        }
        TipText {
            objectName: "streamTooltipTotal"
            strong: true
            text: (chart.k === 1 ? "Total" : "Top " + ["", "", "two", "three", "four", "five"][chart.k]) + ": "
                  + Fmt.plays(tip.visible ? (chart.geometry.totals[chart.hoverIndex] || 0) : 0)
        }
        Repeater {
            model: tip.visible ? chart.artists : []
            Row {
                required property int index
                required property var modelData
                spacing: 6
                Rectangle {
                    anchors.verticalCenter: parent.verticalCenter
                    width: 10
                    height: 10
                    radius: 3
                    color: Theme.series[index]
                }
                TipText {
                    text: modelData.name + " · " + Fmt.number(tip.point.counts[index] || 0)
                    color: Theme.text
                }
            }
        }
    }
}
