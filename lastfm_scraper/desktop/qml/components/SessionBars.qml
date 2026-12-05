import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import ".."
import "format.js" as Fmt

// The longest listening sessions as horizontal bars on one local time-of-day axis that covers them
// all (hours past 24 when a session runs over midnight): the date on the left, an accent gradient
// bar, and "4.6 h · 56 tracks" above it.
Item {
    id: chart
    property var sessions: ({count: 0, median: 0, longest: [], axisStart: 0, axisEnd: 24})

    readonly property var rows: sessions.longest || []
    readonly property real dateWidth: 92
    readonly property real x0: dateWidth
    readonly property real x1: width - 8
    readonly property real rowHeight: 40
    readonly property real a0: (sessions.axisStart || 0) * 60          // axis, minutes after local midnight
    readonly property real a1: Math.max(a0 + 60, (sessions.axisEnd || 24) * 60)
    readonly property int tickStep: {
        var hours = (a1 - a0) / 60
        var steps = [1, 2, 3, 4, 6, 12]
        for (var i = 0; i < steps.length; i++)
            if (hours / steps[i] <= 6)
                return steps[i]
        return 12
    }
    readonly property var tickHours: {
        var out = []
        for (var h = Math.ceil(a0 / 60 / tickStep) * tickStep; h * 60 <= a1; h += tickStep)
            out.push(h)
        return out
    }

    function mx(minute) { return x0 + (x1 - x0) * (minute - a0) / (a1 - a0) }
    function hoursText(h) { return Number(h).toLocaleString(Qt.locale(), "f", 1) + " h" }

    implicitHeight: 3 * rowHeight + 26

    Repeater {
        model: chart.tickHours
        Item {
            required property int modelData
            Rectangle {
                x: Math.round(chart.mx(modelData * 60))
                y: 0
                width: 1
                height: chart.rows.length * chart.rowHeight
                color: Theme.border
                opacity: 0.6
            }
            Label {
                x: chart.mx(modelData * 60) - width / 2
                y: chart.rows.length * chart.rowHeight + 6
                text: Fmt.hour(modelData)
                font.pixelSize: 11
                color: Theme.dim
            }
        }
    }

    Repeater {
        objectName: "sessionBars"
        model: chart.rows
        Item {
            required property int index
            required property var modelData
            y: index * chart.rowHeight
            width: chart.width
            height: chart.rowHeight

            Label {
                y: bar.y + (bar.height - height) / 2
                width: chart.dateWidth - 10
                text: new Date(modelData.start).toLocaleDateString(Qt.locale(), "MMM d, yyyy")
                font.pixelSize: 12
                color: Theme.dim
                elide: Text.ElideRight
            }
            Label {
                objectName: "sessionLabel"
                x: Math.max(chart.x0, Math.min(chart.width - width, bar.x))
                y: 2
                text: chart.hoursText(modelData.hours) + " · " + Fmt.number(modelData.tracks)
                      + (modelData.tracks === 1 ? " track" : " tracks")
                font.pixelSize: 12
                font.bold: true
                color: Theme.text
            }
            Rectangle {
                id: bar
                x: chart.mx(modelData.startMinute)
                y: 20
                width: Math.max(6, chart.mx(modelData.endMinute) - x)
                height: 14
                radius: 7
                gradient: Gradient {
                    orientation: Gradient.Horizontal
                    GradientStop { position: 0.0; color: Qt.darker(Theme.accent, Theme.light ? 1.0 : 1.35) }
                    GradientStop { position: 1.0; color: Theme.light ? Qt.lighter(Theme.accent, 1.35) : Theme.accent }
                }
            }
        }
    }
    Label {
        objectName: "sessionsEmpty"
        visible: chart.rows.length === 0
        anchors.centerIn: parent
        text: "No sessions in this range."
        color: Theme.dim
    }
}
