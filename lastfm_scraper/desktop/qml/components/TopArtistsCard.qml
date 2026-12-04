import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// The five most-played artists: round image, "1. Name", count, and a bar relative to #1.
Card {
    id: card
    implicitHeight: column.implicitHeight + 2 * Theme.cardPadding

    ColumnLayout {
        id: column
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Theme.unit + 2

        Label {
            text: "Top artists"
            font.bold: true
            color: Theme.text
        }
        Repeater {
            id: rows
            objectName: "topArtists"
            model: Overview.artists

            ColumnLayout {
                id: row
                required property int rank
                required property string name
                required property int plays
                required property real fraction
                required property string image
                NameActions {
                    artist: row.name
                    track: ""
                }
                spacing: 4
                Layout.fillWidth: true

                RowLayout {
                    spacing: Theme.unit + 4
                    Layout.fillWidth: true

                    Rectangle {                 // a ring in the card colour, then a border
                        implicitWidth: 46
                        implicitHeight: 46
                        radius: width / 2
                        color: Theme.card
                        border.width: 1
                        border.color: Theme.border
                        Artwork {
                            anchors.centerIn: parent
                            width: 40
                            height: 40
                            radius: 20
                            source: row.image
                            name: row.name
                        }
                    }
                    Label {
                        text: row.rank + ". " + row.name
                        color: Theme.text
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                    Label {
                        text: Number(row.plays).toLocaleString(Qt.locale(), "f", 0)
                        color: Theme.dim
                    }
                }
                Rectangle {
                    implicitHeight: 6
                    radius: 3
                    color: Theme.raised
                    Layout.fillWidth: true
                    Rectangle {
                        width: Math.max(height, parent.width * row.fraction)
                        height: parent.height
                        radius: parent.radius
                        color: Theme.accent
                    }
                }
            }
        }
        Label {
            visible: rows.count === 0
            text: "No plays in this range."
            color: Theme.dim
        }
    }
}
