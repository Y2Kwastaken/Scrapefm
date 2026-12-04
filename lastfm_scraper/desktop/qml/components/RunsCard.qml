import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// Recent runs, newest first: #id, status, profile, "mode · Np".
Card {
    ColumnLayout {
        anchors.fill: parent
        spacing: Theme.unit

        Label {
            text: "Recent runs"
            font.bold: true
            color: Theme.text
        }
        ListView {
            id: runsList
            objectName: "runsList"
            WheelScroll { flickable: runsList }
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            model: Collection.runs
            ScrollBar.vertical: ScrollBar {}

            delegate: Item {
                id: runRow
                required property int runId
                required property string status
                required property string username
                required property string mode
                required property int pages
                width: ListView.view.width
                height: Theme.rowHeight

                RowLayout {
                    anchors.fill: parent
                    anchors.rightMargin: Theme.unit
                    spacing: Theme.unit

                    Label {
                        text: "#" + runRow.runId
                        color: Theme.text
                        Layout.preferredWidth: 38
                    }
                    Item {
                        implicitHeight: pill.implicitHeight
                        Layout.preferredWidth: 78
                        StatusPill {
                            id: pill
                            status: runRow.status
                        }
                    }
                    Label {
                        text: runRow.username
                        color: Theme.text
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                    Label {
                        text: runRow.mode + " · " + runRow.pages + "p"
                        color: Theme.dim
                    }
                }
                Rectangle {
                    anchors.bottom: parent.bottom
                    width: parent.width
                    height: 1
                    color: Theme.border
                }
            }
        }
        Label {
            visible: runsList.count === 0
            text: "No runs yet."
            color: Theme.dim
            Layout.fillHeight: true
            Layout.alignment: Qt.AlignTop
        }
    }
}
