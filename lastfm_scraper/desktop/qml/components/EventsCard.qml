import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// The event log with its filters (level, run). A filter change reloads the list in the worker.
Card {
    id: card
    readonly property var levels: ["info", "warning", ""]          // info+ | warning+ | all
    // 12.5 px as a point size (QFont pixel sizes are whole numbers).
    readonly property real monoPoints: Screen.logicalPixelDensity > 0
                                       ? 12.5 * 72 / (Screen.logicalPixelDensity * 25.4) : 9.375

    FontMetrics {
        id: mono
        font.family: Theme.monoFamily
        font.pointSize: card.monoPoints
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: Theme.unit

        RowLayout {
            spacing: Theme.unit + 2
            Layout.fillWidth: true

            Label {
                text: "Events"
                font.bold: true
                color: Theme.text
            }
            Item { Layout.fillWidth: true }
            Label {
                text: "Level"
                color: Theme.dim
            }
            ComboBox {
                objectName: "levelFilter"
                model: ["info+", "warning+", "all"]
                currentIndex: card.levels.indexOf(Collection.eventLevel)
                implicitHeight: 30
                Layout.preferredWidth: 110
                onActivated: index => Collection.setEventFilter(card.levels[index], Collection.eventRun)
            }
            Label {
                text: "Run"
                color: Theme.dim
            }
            ComboBox {
                objectName: "runFilter"
                model: ["current", "all"]
                currentIndex: Collection.eventRun === "current" ? 0 : 1
                displayText: currentIndex === 0 && Collection.runId > 0 ? "current #" + Collection.runId : currentText
                implicitHeight: 30
                Layout.preferredWidth: 130
                onActivated: index => Collection.setEventFilter(Collection.eventLevel, index === 0 ? "current" : "all")
            }
        }
        ListView {
            id: eventsList
            objectName: "eventsList"
            WheelScroll { flickable: eventsList }
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            model: Collection.events
            ScrollBar.vertical: ScrollBar {}
            onCountChanged: positionViewAtEnd()

            delegate: Item {
                id: eventRow
                required property string at
                required property string level
                required property string kind
                required property string message
                width: ListView.view.width
                height: Theme.eventRowHeight

                RowLayout {
                    anchors.fill: parent
                    anchors.rightMargin: Theme.unit
                    spacing: Theme.unit + 4

                    Label {
                        text: eventRow.at.slice(11)
                        color: Theme.dim
                        font: mono.font
                    }
                    Label {
                        text: eventRow.level
                        color: eventRow.level === "error" ? Theme.err : eventRow.level === "warning" ? Theme.warn
                             : eventRow.level === "info" ? Theme.accentText : Theme.dim
                        font: mono.font
                        Layout.preferredWidth: mono.averageCharacterWidth * 7
                    }
                    Label {
                        text: eventRow.kind
                        color: Theme.text
                        font: mono.font
                        elide: Text.ElideRight
                        Layout.preferredWidth: mono.averageCharacterWidth * 16
                    }
                    Label {
                        text: eventRow.message
                        color: Theme.dim
                        font: mono.font
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                }
            }
        }
    }
}
