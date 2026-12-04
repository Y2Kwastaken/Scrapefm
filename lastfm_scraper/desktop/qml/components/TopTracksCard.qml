import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// The five most-played tracks: album cover (or a monogram), name over artist, "N plays" pill.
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
            text: "Top tracks"
            font.bold: true
            color: Theme.text
        }
        Repeater {
            id: rows
            objectName: "topTracks"
            model: Overview.tracks

            RowLayout {
                id: row
                required property int rank
                required property string name
                required property string artist
                required property int plays
                required property string image
                NameActions {
                    artist: row.artist
                    track: row.name
                }
                spacing: Theme.unit + 4
                Layout.fillWidth: true

                Artwork {
                    source: row.image
                    name: row.name
                    radius: 8
                    shadow: true
                    Layout.preferredWidth: 44
                    Layout.preferredHeight: 44
                }
                ColumnLayout {
                    spacing: 1
                    Layout.fillWidth: true
                    Label {
                        text: row.name
                        font.weight: Font.DemiBold
                        color: Theme.text
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                    Label {
                        text: row.artist
                        font.pixelSize: 12
                        color: Theme.dim
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                }
                Rectangle {
                    implicitWidth: pill.implicitWidth + 2 * Theme.unit + 4
                    implicitHeight: pill.implicitHeight + Theme.unit
                    radius: height / 2
                    color: Theme.accentTint
                    Label {
                        id: pill
                        anchors.centerIn: parent
                        text: Number(row.plays).toLocaleString(Qt.locale(), "f", 0) + (row.plays === 1 ? " play" : " plays")
                        font.pixelSize: 12
                        color: Theme.accentText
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
