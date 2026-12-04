import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// Search the shown profile's stored plays (Ctrl+F): artists, tracks and albums whose name contains
// the text. A result opens its artist's page.
Dialog {
    id: dialog
    objectName: "searchDialog"
    title: "Search"
    parent: Overlay.overlay
    anchors.centerIn: parent
    modal: true
    standardButtons: Dialog.Close
    Overlay.modal: Rectangle { color: Theme.scrim }
    width: Math.min(640, parent ? parent.width - 2 * Theme.windowMargin : 640)
    height: Math.min(640, parent ? parent.height - 2 * Theme.windowMargin : 640)
    readonly property var r: Explore.results
    readonly property bool empty: (r.artists || []).length + (r.tracks || []).length + (r.albums || []).length === 0

    onOpened: { field.selectAll(); field.forceActiveFocus() }

    Timer {
        id: debounce
        interval: 250
        onTriggered: Explore.search(field.text)
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: Theme.unit + 4

        TextField {
            id: field
            objectName: "searchField"
            placeholderText: "Artist, track or album"
            implicitHeight: Theme.buttonHeight
            Layout.fillWidth: true
            onTextEdited: debounce.restart()
            onAccepted: { debounce.stop(); Explore.search(text) }
        }
        Label {
            objectName: "searchNothing"
            visible: field.text.trim() !== "" && !Explore.searching && dialog.r.text !== undefined && dialog.empty
            text: "Nothing found."
            color: Theme.dim
        }
        ScrollView {
            id: scroller
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: availableWidth
            clip: true
            ColumnLayout {
                width: scroller.availableWidth
                WheelScroll { flickable: scroller.contentItem }
                spacing: Theme.unit + 4
                Repeater {
                    model: [["Artists", "artists"], ["Tracks", "tracks"], ["Albums", "albums"]]
                    ColumnLayout {
                        id: group
                        required property var modelData
                        visible: (dialog.r[modelData[1]] || []).length > 0
                        spacing: 4
                        Layout.fillWidth: true
                        Label { text: group.modelData[0]; font.bold: true; color: Theme.text }
                        StoryList {
                            prefix: "search_" + group.modelData[1]
                            rows: dialog.r[group.modelData[1]] || []
                            Layout.fillWidth: true
                        }
                    }
                }
            }
        }
    }
}
