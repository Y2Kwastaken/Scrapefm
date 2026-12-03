import QtQuick
import QtQuick.Controls
import QtQuick.Shapes
import QtQuick.Effects
import ".."

// A smooth gradient area chart of [{t: epoch ms, count}] (Catmull-Rom through the points, drawn as
// cubic Béziers), three gridlines, five date ticks, dots on the peak and the last point, and a
// hover crosshair with a tooltip. Colours: Theme.accent only.
Item {
    id: chart
    property var points: []
    property string bucket: "day"

    readonly property int n: points.length
    readonly property real maxCount: {
        var m = 0
        for (var i = 0; i < n; i++)
            m = Math.max(m, points[i].count)
        return m
    }
    readonly property int peakIndex: {
        var best = -1, m = -1
        for (var i = 0; i < n; i++)
            if (points[i].count > m) { m = points[i].count; best = i }
        return best
    }
    readonly property real step: niceStep(maxCount / 3)
    readonly property real yMax: Math.max(1, step * 3)
    readonly property real x0: 44
    readonly property real x1: width - 10
    readonly property real y0: 24
    readonly property real y1: height - 22
    property int hoverIndex: -1
    property bool clickable: false      // a click on a point sends pointClicked(index)
    property string clickHint: ""       // shown in the tooltip while clickable, "%1" = the point's year
    signal pointClicked(int index)
    // The first point whose bucket hasn't ended (its count is "so far"); n if none. From there on
    // the line is dashed.
    readonly property int firstPartial: {
        for (var i = 0; i < n; i++)
            if (points[i].partial)
                return i
        return n
    }
    readonly property bool effects: GraphicsInfo.api !== GraphicsInfo.Software

    function niceStep(raw) {
        if (raw <= 1)
            return 1
        var mag = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10))
        var steps = mag >= 10 ? [1, 2, 2.5, 5, 10] : [1, 2, 5, 10]
        for (var i = 0; i < steps.length; i++)
            if (steps[i] * mag >= raw)
                return steps[i] * mag
        return 10 * mag
    }
    function px(i) {
        return n <= 1 ? (x0 + x1) / 2 : x0 + (x1 - x0) * i / (n - 1)
    }
    function py(v) {
        return y1 - (y1 - y0) * v / yMax
    }
    function short(v) {
        if (v >= 1000000)
            return (v / 1000000).toLocaleString(Qt.locale(), "f", v % 1000000 ? 1 : 0) + "M"
        if (v >= 1000)
            return (v / 1000).toLocaleString(Qt.locale(), "f", v % 1000 ? 1 : 0) + "k"
        return v.toLocaleString(Qt.locale(), "f", 0)
    }
    function number(v) {
        return Number(v).toLocaleString(Qt.locale(), "f", 0)
    }
    function dateLabel(t) {
        var d = new Date(t)
        if (bucket === "year")
            return d.toLocaleDateString(Qt.locale(), "yyyy")
        if (bucket === "month")
            return d.toLocaleDateString(Qt.locale(), "MMM yyyy")
        return d.toLocaleDateString(Qt.locale(), "d MMM")
    }
    function longLabel(t) {
        var d = new Date(t)
        if (bucket === "year")
            return d.toLocaleDateString(Qt.locale(), "yyyy")
        if (bucket === "month")
            return d.toLocaleDateString(Qt.locale(), "MMMM yyyy")
        if (bucket === "week")
            return "Week of " + d.toLocaleDateString(Qt.locale(), "d MMM yyyy")
        return d.toLocaleDateString(Qt.locale(), "ddd d MMM yyyy")
    }
    function clampY(y) {
        return Math.max(y0, Math.min(y1, y))
    }
    // "M x y C ..." through the points ``from`` to ``to`` (default: all); control points clamped to the
    // plot so the curve never dips below 0, and taken from the whole series so pieces join smoothly.
    function linePath(from, to) {
        if (from === undefined) {
            from = 0
            to = n - 1
        }
        if (n === 0 || width <= 0 || to <= from && n > 1)
            return "M 0 0"
        if (n === 1)
            return "M " + x0 + " " + py(points[0].count) + " L " + x1 + " " + py(points[0].count)
        var xs = [], ys = []
        for (var i = 0; i < n; i++) {
            xs.push(px(i))
            ys.push(py(points[i].count))
        }
        var d = "M " + xs[from] + " " + ys[from]
        for (i = from; i < to; i++) {
            var a = Math.max(0, i - 1), b = Math.min(n - 1, i + 2)
            var c1x = xs[i] + (xs[i + 1] - xs[a]) / 6, c1y = clampY(ys[i] + (ys[i + 1] - ys[a]) / 6)
            var c2x = xs[i + 1] - (xs[b] - xs[i]) / 6, c2y = clampY(ys[i + 1] - (ys[b] - ys[i]) / 6)
            d += " C " + c1x + " " + c1y + " " + c2x + " " + c2y + " " + xs[i + 1] + " " + ys[i + 1]
        }
        return d
    }
    readonly property string line: linePath()
    readonly property string solidLine: n === 1 ? (firstPartial === 0 ? "M 0 0" : line)
                                                : linePath(0, Math.max(0, firstPartial - 1))
    readonly property string dashedLine: n === 1 ? (firstPartial === 0 ? line : "M 0 0")
                                                 : linePath(Math.max(0, firstPartial - 1), firstPartial < n ? n - 1 : 0)
    readonly property string area: n === 0 ? "M 0 0" : line + " L " + (n === 1 ? x1 : px(n - 1)) + " " + y1
                                                       + " L " + (n === 1 ? x0 : px(0)) + " " + y1 + " Z"
    readonly property var ticks: {
        if (n === 0)
            return []
        var out = []
        for (var k = 0; k < 5; k++) {
            var i = Math.round((n - 1) * k / 4)
            if (out.indexOf(i) < 0)
                out.push(i)
        }
        return out
    }

    // ---- gridlines and their labels
    Repeater {
        model: 3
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
                x: 0
                width: chart.x0 - 8
                y: chart.py(parent.value) - height / 2
                horizontalAlignment: Text.AlignRight
                text: chart.short(parent.value)
                font.pixelSize: 11
                color: Theme.dim
            }
        }
    }
    Rectangle {                         // the baseline
        x: chart.x0
        y: Math.round(chart.y1)
        width: chart.x1 - chart.x0
        height: 1
        color: Theme.border
    }

    // ---- the area and the line
    Shape {
        objectName: "timelineShape"
        anchors.fill: parent
        visible: chart.n > 0
        preferredRendererType: Shape.CurveRenderer

        ShapePath {
            strokeWidth: -1
            strokeColor: "transparent"
            fillGradient: LinearGradient {
                x1: 0; y1: chart.y0
                x2: 0; y2: chart.y1
                GradientStop { position: 0; color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0.32) }
                GradientStop { position: 1; color: Qt.rgba(Theme.accent.r, Theme.accent.g, Theme.accent.b, 0) }
            }
            PathSvg { path: chart.area }
        }
        ShapePath {
            strokeWidth: 2.25
            strokeColor: Theme.accent
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            joinStyle: ShapePath.RoundJoin
            PathSvg { path: chart.solidLine }
        }
        ShapePath {                     // the period that hasn't ended: "so far"
            strokeWidth: 2.25
            strokeColor: Theme.accent
            strokeStyle: ShapePath.DashLine
            dashPattern: [2, 2.5]
            fillColor: "transparent"
            PathSvg { path: chart.dashedLine }
        }
    }

    // ---- date ticks
    Repeater {
        model: chart.ticks
        Label {
            required property int modelData
            readonly property real cx: chart.px(modelData)
            x: Math.max(chart.x0 - 10, Math.min(chart.width - width, cx - width / 2))
            y: chart.y1 + 5
            text: chart.dateLabel(chart.points[modelData].t)
            font.pixelSize: 11
            color: Theme.dim
        }
    }

    // ---- peak and last point
    component Dot: Rectangle {
        width: 9
        height: 9
        radius: 4.5
        color: Theme.accent
        border.width: 2
        border.color: Theme.card
    }
    Dot {
        objectName: "peakDot"
        visible: chart.peakIndex >= 0 && chart.peakIndex < chart.n && chart.maxCount > 0
        x: chart.px(Math.max(0, chart.peakIndex)) - width / 2
        y: chart.py(chart.maxCount) - height / 2
    }
    Label {
        objectName: "peakLabel"
        visible: chart.peakIndex >= 0 && chart.peakIndex < chart.n && chart.maxCount > 0
        text: visible ? "Peak " + chart.number(chart.maxCount) + " · " + chart.dateLabel(chart.points[chart.peakIndex].t) : ""
        x: Math.max(chart.x0, Math.min(chart.width - width, chart.px(Math.max(0, chart.peakIndex)) - width / 2))
        y: chart.py(chart.maxCount) - height - 6
        font.pixelSize: 11
        font.bold: true
        color: Theme.text
    }
    Dot {
        objectName: "lastDot"
        visible: chart.n > 1 && chart.n - 1 !== chart.peakIndex && chart.firstPartial === chart.n
        x: chart.px(chart.n - 1) - width / 2
        y: chart.n > 0 ? chart.py(chart.points[chart.n - 1].count) - height / 2 : 0
    }

    // ---- hover crosshair
    MouseArea {
        id: hover
        objectName: "timelineHover"
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: chart.clickable ? Qt.LeftButton : Qt.NoButton
        cursorShape: chart.clickable && chart.hoverIndex >= 0 ? Qt.PointingHandCursor : Qt.ArrowCursor
        onClicked: {
            if (chart.clickable && chart.hoverIndex >= 0)
                chart.pointClicked(chart.hoverIndex)
        }
        onPositionChanged: mouse => {
            if (chart.n === 0) {
                chart.hoverIndex = -1
                return
            }
            var f = chart.n <= 1 ? 0 : (mouse.x - chart.x0) / (chart.x1 - chart.x0) * (chart.n - 1)
            chart.hoverIndex = Math.max(0, Math.min(chart.n - 1, Math.round(f)))
        }
        onExited: chart.hoverIndex = -1
    }
    Item {
        id: crosshair
        visible: chart.hoverIndex >= 0 && chart.hoverIndex < chart.n
        readonly property var point: visible ? chart.points[chart.hoverIndex] : ({t: 0, count: 0})
        readonly property real cx: chart.px(Math.max(0, chart.hoverIndex))
        readonly property real cy: chart.py(point.count)
        anchors.fill: parent

        Rectangle {
            x: Math.round(crosshair.cx)
            y: chart.y0
            width: 1
            height: chart.y1 - chart.y0
            color: Theme.dim
            opacity: 0.6
        }
        Dot {
            x: crosshair.cx - width / 2
            y: crosshair.cy - height / 2
        }
        Rectangle {
            id: tipShape
            visible: false
            anchors.fill: tip
            radius: tip.radius
            color: Theme.raised
            layer.enabled: chart.effects
        }
        MultiEffect {
            visible: chart.effects && crosshair.visible
            anchors.fill: tipShape
            source: tipShape
            shadowEnabled: true
            shadowColor: "#000000"
            shadowOpacity: Theme.light ? 0.18 : 0.45
            shadowBlur: 0.6
            shadowVerticalOffset: 3
            autoPaddingEnabled: true
        }
        Rectangle {
            id: tip
            objectName: "timelineTooltip"
            readonly property real gap: 12
            width: tipColumn.implicitWidth + 20
            height: tipColumn.implicitHeight + 14
            x: crosshair.cx + gap + width > chart.width ? crosshair.cx - gap - width : crosshair.cx + gap
            y: Math.max(0, Math.min(chart.height - height, crosshair.cy - height / 2))
            radius: 8
            color: Theme.raised
            border.width: 1
            border.color: Theme.border

            Column {
                id: tipColumn
                anchors.centerIn: parent
                spacing: 2
                Label {
                    text: crosshair.visible ? chart.longLabel(crosshair.point.t) : ""
                    font.pixelSize: 12
                    color: Theme.dim
                }
                Label {
                    objectName: "tooltipCount"
                    text: chart.number(crosshair.point.count) + (crosshair.point.count === 1 ? " scrobble" : " scrobbles")
                          + (crosshair.point.partial ? " so far" : "")
                    font.pixelSize: 13
                    font.bold: true
                    color: Theme.text
                }
                Label {
                    objectName: "tooltipHint"
                    visible: chart.clickable && chart.clickHint !== ""
                    text: visible ? chart.clickHint.arg(new Date(crosshair.point.t).getFullYear()) : ""
                    font.pixelSize: 11
                    color: Theme.dim
                }
            }
        }
    }
}
