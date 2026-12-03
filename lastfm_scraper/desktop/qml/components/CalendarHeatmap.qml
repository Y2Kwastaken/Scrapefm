import QtQuick
import QtQuick.Controls
import ".."
import "format.js" as Fmt

// Plays per local day on a 5-step ramp (Theme.heatRamp; 0 plays = raised). Up to ~45 days: a
// Monday-first month grid with the day number in each cell; longer: a year view, 53 week columns.
// Bin edges come from the data (see insights.calendar_bins); "Fewer … More (N+)" legend; a tooltip
// per cell.
Item {
    id: cal
    property var calendar: ({mode: "month", cells: [], edges: [2, 3, 4, 5], max: 0})

    readonly property bool month: calendar.mode === "month"
    readonly property var cells: calendar.cells || []
    readonly property int columns: month ? 7 : Math.ceil(cells.length / 7)
    readonly property int rows: month ? Math.ceil(cells.length / 7) : 7
    readonly property real gap: month ? 4 : (width >= 560 ? 2 : 1)
    readonly property real labelWidth: month ? 0 : 24
    readonly property real headerHeight: 16
    readonly property real cell: columns > 0
        ? Math.max(2, Math.min(month ? 40 : 14, (width - labelWidth - (columns - 1) * gap) / columns)) : 0
    readonly property real gridWidth: columns * cell + (columns - 1) * gap
    readonly property real gridLeft: labelWidth + Math.max(0, (width - labelWidth - gridWidth) / 2)
    readonly property var weekdays: ["M", "T", "W", "T", "F", "S", "S"]
    property int hoverCell: -1
    onCalendarChanged: hoverCell = -1
    // Year view: a month name over each column holding that month's first Monday (not the last column).
    readonly property var monthLabels: {
        var out = []
        if (month)
            return out
        var last = -100
        for (var c = 0; c < columns - 1 && c * 7 < cells.length; c++) {
            var d = new Date(cells[c * 7].t)
            if (d.getDate() <= 7 && (c - last) * (cell + gap) >= 26) {      // room for "Sep"
                out.push({column: c, text: d.toLocaleDateString(Qt.locale(), "MMM")})
                last = c
            }
        }
        return out
    }

    function col(i) { return month ? i % 7 : Math.floor(i / 7) }
    function row(i) { return month ? Math.floor(i / 7) : i % 7 }
    function cellX(i) { return gridLeft + col(i) * (cell + gap) }
    function cellY(i) { return headerHeight + row(i) * (cell + gap) }
    function fill(c) {
        if (!c.inRange)
            return "transparent"
        return c.level > 0 ? Theme.heatRamp[c.level - 1] : Theme.raised
    }

    implicitHeight: headerHeight + rows * (cell + gap) + 30

    // ---- header: weekday letters (month grid) or month names (year view)
    Repeater {
        model: cal.month ? 7 : 0
        Label {
            required property int index
            x: cal.gridLeft + index * (cal.cell + cal.gap) + (cal.cell - width) / 2
            y: 0
            text: cal.weekdays[index]
            font.pixelSize: 10
            color: Theme.dim
        }
    }
    Repeater {
        model: cal.monthLabels
        Label {
            required property var modelData
            x: cal.cellX(modelData.column * 7)
            y: 0
            text: modelData.text
            font.pixelSize: 10
            color: Theme.dim
        }
    }
    Repeater {
        model: cal.month ? 0 : [0, 2, 4]
        Label {
            required property int modelData
            x: 0
            y: cal.headerHeight + modelData * (cal.cell + cal.gap) + (cal.cell - height) / 2
            text: ["Mon", "", "Wed", "", "Fri"][modelData]
            font.pixelSize: 9
            color: Theme.dim
        }
    }

    // ---- cells
    Repeater {
        objectName: "calendarCells"
        model: cal.cells
        Rectangle {
            required property int index
            required property var modelData
            readonly property var c: modelData
            x: cal.cellX(index)
            y: cal.cellY(index)
            width: cal.cell
            height: cal.cell
            radius: cal.month ? 6 : Math.min(3, cal.cell * 0.3)
            color: cal.fill(c)
            border.width: cal.hoverCell === index && c.inRange ? 1.5 : 0
            border.color: Theme.text

            Label {
                visible: cal.month && parent.c.inRange
                x: 4
                y: 2
                text: parent.c.day
                font.pixelSize: 10
                color: parent.c.level > 0 ? Theme.heatRampText[parent.c.level - 1] : Theme.dim
            }
        }
    }

    // ---- legend
    Row {
        objectName: "calendarLegend"
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        spacing: 4
        Label {
            text: "Fewer"
            font.pixelSize: 11
            color: Theme.dim
            anchors.verticalCenter: parent.verticalCenter
        }
        Repeater {
            model: 5
            Rectangle {
                required property int index
                anchors.verticalCenter: parent.verticalCenter
                width: 12
                height: 12
                radius: 3
                color: Theme.heatRamp[index]
            }
        }
        Label {
            objectName: "calendarMore"
            text: "More (" + Fmt.number(cal.calendar.edges ? cal.calendar.edges[3] : 5) + "+)"
            font.pixelSize: 11
            color: Theme.dim
            anchors.verticalCenter: parent.verticalCenter
        }
    }

    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.NoButton
        onPositionChanged: mouse => {
            var c = Math.floor((mouse.x - cal.gridLeft) / (cal.cell + cal.gap))
            var r = Math.floor((mouse.y - cal.headerHeight) / (cal.cell + cal.gap))
            var i = c < 0 || r < 0 || c >= cal.columns || r >= cal.rows ? -1 : (cal.month ? r * 7 + c : c * 7 + r)
            cal.hoverCell = i >= 0 && i < cal.cells.length && cal.cells[i].inRange ? i : -1
        }
        onExited: cal.hoverCell = -1
    }
    ChartTip {
        id: tip
        objectName: "calendarTooltip"
        visible: cal.hoverCell >= 0 && cal.hoverCell < cal.cells.length
        readonly property var c: visible ? cal.cells[cal.hoverCell] : ({t: 0, count: 0})
        pointX: cal.cellX(Math.max(0, cal.hoverCell)) + cal.cell / 2
        pointY: cal.cellY(Math.max(0, cal.hoverCell)) + cal.cell / 2
        TipText {
            text: tip.visible ? Fmt.day(tip.c.t) : ""
        }
        TipText {
            objectName: "calendarTooltipCount"
            strong: true
            text: Fmt.plays(tip.c.count)
        }
    }
}
