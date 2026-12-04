import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Effects
import LastfmScrape
import ".."
import "format.js" as Fmt

// Tracks on repeat: a 38 px cover, the name, "artist · day", and one glowing accent dot per play
// (at most 12, then "+n").
ColumnLayout {
    id: list
    property var model: Insights.repeats
    readonly property int maxDots: 12
    readonly property bool effects: GraphicsInfo.api !== GraphicsInfo.Software

    spacing: 10

    Repeater {
        id: rows
        objectName: "repeatList"
        model: list.model
        RowLayout {
            id: row
            required property int rank
            required property string name
            required property string artist
            required property int plays
            required property real day
            required property string image
            NameActions {
                artist: row.artist
                track: row.name
            }
            spacing: 10
            Layout.fillWidth: true

            Artwork {
                objectName: "repeatArt" + row.rank
                source: row.image
                name: row.name
                radius: 6
                Layout.preferredWidth: 38
                Layout.preferredHeight: 38
            }
            ColumnLayout {
                spacing: 0
                Layout.fillWidth: true
                Label {
                    text: row.name
                    color: Theme.text
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
                Label {
                    text: row.artist + " · " + new Date(row.day).toLocaleDateString(Qt.locale(), "ddd d MMM yyyy")
                    font.pixelSize: 12
                    color: Theme.dim
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
            }
            Item {
                implicitWidth: dots.implicitWidth + 8
                implicitHeight: 16
                Row {
                    id: dots
                    anchors.verticalCenter: parent.verticalCenter
                    x: 4
                    spacing: 4
                    layer.enabled: list.effects
                    layer.effect: MultiEffect {
                        shadowEnabled: true
                        shadowColor: Theme.accent
                        shadowOpacity: Theme.light ? 0.5 : 0.9
                        shadowBlur: 0.4
                        shadowHorizontalOffset: 0
                        shadowVerticalOffset: 0
                        autoPaddingEnabled: true
                    }
                    Repeater {
                        model: Math.min(row.plays, list.maxDots)
                        Rectangle {
                            width: 8
                            height: 8
                            radius: 4
                            color: Theme.accent
                        }
                    }
                }
            }
            Label {
                objectName: "repeatMore"
                visible: row.plays > list.maxDots
                text: "+" + (row.plays - list.maxDots)
                font.pixelSize: 12
                font.bold: true
                color: Theme.dim
            }
        }
    }
    Label {
        objectName: "repeatsEmpty"
        visible: rows.count === 0
        text: "Nothing on repeat: no track was played 5 or more times in one day."
        color: Theme.dim
        wrapMode: Text.Wrap
        Layout.fillWidth: true
    }
}
