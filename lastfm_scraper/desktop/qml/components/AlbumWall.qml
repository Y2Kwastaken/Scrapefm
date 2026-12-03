import QtQuick
import QtQuick.Controls
import LastfmScrape
import ".."
import "format.js" as Fmt

// The top albums as a bento grid: 6 columns, 62 px rows, 6 px gaps, tile size by rank from a fixed
// template (#1 3x3, #2 3x2, #3 and #5 2x2, the rest 1x1; 30 cells). Each tile: the cached cover
// (else a hue gradient), a dark bottom gradient, the name, and "artist · N plays" on big tiles.
Item {
    id: wall
    property var model: Insights.albums

    readonly property int columns: 6
    readonly property real rowHeight: 62
    readonly property real gap: 6
    readonly property real colWidth: (width - (columns - 1) * gap) / columns
    // [column, row, width, height] per rank.
    readonly property var slots: [[0, 0, 3, 3], [3, 0, 3, 2], [3, 2, 2, 2], [5, 2, 1, 1], [0, 3, 2, 2],
                                  [5, 3, 1, 1], [2, 3, 1, 1], [2, 4, 1, 1], [3, 4, 1, 1], [4, 4, 1, 1], [5, 4, 1, 1]]

    implicitHeight: 5 * rowHeight + 4 * gap

    Repeater {
        id: tiles
        objectName: "albumTiles"
        model: wall.model
        Item {
            id: tile
            required property int rank
            required property string name
            required property string artist
            required property int plays
            required property string image
            readonly property var slot: wall.slots[Math.min(rank, wall.slots.length) - 1]
            readonly property bool big: slot[2] * slot[3] >= 4
            visible: rank <= wall.slots.length
            x: slot[0] * (wall.colWidth + wall.gap)
            y: slot[1] * (wall.rowHeight + wall.gap)
            width: slot[2] * wall.colWidth + (slot[2] - 1) * wall.gap
            height: slot[3] * wall.rowHeight + (slot[3] - 1) * wall.gap

            Artwork {
                objectName: "albumArt" + tile.rank
                anchors.fill: parent
                source: tile.image
                name: tile.name
                radius: 8
                hueFallback: true
            }
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: Math.min(parent.height, tile.big ? 72 : 44)
                radius: 8
                gradient: Gradient {
                    GradientStop { position: 0.0; color: Qt.rgba(0, 0, 0, 0) }
                    GradientStop { position: 1.0; color: Qt.rgba(0, 0, 0, 0.78) }
                }
            }
            Column {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                anchors.margins: tile.big ? 10 : 6
                spacing: 1
                Label {
                    width: parent.width
                    text: tile.name
                    font.pixelSize: tile.big ? 14 : 10
                    font.bold: true
                    color: "#FFFFFF"
                    elide: Text.ElideRight
                }
                Label {
                    visible: tile.big
                    width: parent.width
                    text: tile.artist + " · " + Fmt.plays(tile.plays)
                    font.pixelSize: 12
                    color: Qt.rgba(1, 1, 1, 0.85)
                    elide: Text.ElideRight
                }
            }
            ToolTip.visible: hover.containsMouse
            ToolTip.text: tile.name + " · " + tile.artist + " · " + Fmt.plays(tile.plays)
            MouseArea {
                id: hover
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.NoButton
            }
        }
    }
    Label {
        objectName: "albumWallEmpty"
        visible: tiles.count === 0
        anchors.centerIn: parent
        text: "No albums played in this range."
        color: Theme.dim
    }
}
