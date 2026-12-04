import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// Two calendar years side by side, and the artists that rose and fell between them.
Dialog {
    id: dialog
    objectName: "compareDialog"
    title: "Compare years"
    parent: Overlay.overlay
    anchors.centerIn: parent
    modal: true
    standardButtons: Dialog.Close
    Overlay.modal: Rectangle { color: Theme.scrim }
    width: Math.min(920, parent ? parent.width - 2 * Theme.windowMargin : 920)
    height: Math.min(780, parent ? parent.height - 2 * Theme.windowMargin : 780)
    readonly property var c: Explore.comparison
    readonly property bool ready: c.a !== undefined
    readonly property var years: Overview.years.slice().reverse()      // oldest first

    function number(n) { return Number(n).toLocaleString(Qt.locale(), "f", 0) }
    function run() {
        if (yearA.currentIndex >= 0 && yearB.currentIndex >= 0)
            Explore.compareYears(years[yearA.currentIndex], years[yearB.currentIndex])
    }

    onOpened: {
        if (years.length >= 2 && !ready) {
            yearA.currentIndex = years.length - 2
            yearB.currentIndex = years.length - 1
        }
        run()
    }

    component Side: ColumnLayout {
        id: side
        property var s: ({})
        spacing: Theme.unit + 2
        Label {
            text: side.s.year !== undefined ? String(side.s.year) : ""
            font.pixelSize: 22
            font.bold: true
            color: Theme.text
        }
        GridLayout {
            columns: 2
            columnSpacing: Theme.cardPadding
            rowSpacing: 2
            Repeater {
                model: side.s.year === undefined ? [] : [
                    ["Plays", dialog.number(side.s.plays)], ["Artists", dialog.number(side.s.artists)],
                    ["Tracks", dialog.number(side.s.tracks)], ["Days with plays", dialog.number(side.s.activeDays)],
                    ["Plays a day", String(side.s.perDay)], ["At night", side.s.nightPct + " %"]]
                Label {
                    required property var modelData
                    text: modelData[0] + ":  " + modelData[1]
                    color: Theme.dim
                }
            }
        }
        Label { text: "Top artists"; font.bold: true; color: Theme.text; Layout.topMargin: Theme.unit }
        StoryList {
            prefix: "compareTop" + (side.s.year || "")
            rows: side.s.top || []
            Layout.fillWidth: true
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: Theme.cardPadding

        RowLayout {
            spacing: Theme.unit
            Label {
                visible: dialog.years.length < 2
                text: "Comparing needs plays in two different years."
                color: Theme.dim
            }
            ComboBox {
                id: yearA
                objectName: "compareYearA"
                visible: dialog.years.length >= 2
                model: dialog.years
                implicitHeight: Theme.buttonHeight
                onActivated: dialog.run()
            }
            Label { visible: dialog.years.length >= 2; text: "vs"; color: Theme.dim }
            ComboBox {
                id: yearB
                objectName: "compareYearB"
                visible: dialog.years.length >= 2
                model: dialog.years
                implicitHeight: Theme.buttonHeight
                onActivated: dialog.run()
            }
            Label { visible: Explore.comparing; text: "Loading…"; color: Theme.dim }
        }

        ScrollView {
            id: scroller
            visible: dialog.ready
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: availableWidth
            clip: true
            ColumnLayout {
                width: scroller.availableWidth
                WheelScroll { flickable: scroller.contentItem }
                spacing: Theme.cardPadding
                RowLayout {
                    spacing: 2 * Theme.cardPadding
                    Layout.fillWidth: true
                    Side { s: dialog.ready ? dialog.c.a : ({}); Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop }
                    Side { s: dialog.ready ? dialog.c.b : ({}); Layout.fillWidth: true; Layout.preferredWidth: 1; Layout.alignment: Qt.AlignTop }
                }
                RowLayout {
                    spacing: 2 * Theme.cardPadding
                    Layout.fillWidth: true
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        Layout.alignment: Qt.AlignTop
                        Label { text: "Rose"; font.bold: true; color: Theme.text }
                        StoryList { prefix: "risers"; rows: dialog.ready ? dialog.c.risers : []; Layout.fillWidth: true }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.preferredWidth: 1
                        Layout.alignment: Qt.AlignTop
                        Label { text: "Fell"; font.bold: true; color: Theme.text }
                        StoryList { prefix: "fallers"; rows: dialog.ready ? dialog.c.fallers : []; Layout.fillWidth: true }
                    }
                }
            }
        }
    }
}
