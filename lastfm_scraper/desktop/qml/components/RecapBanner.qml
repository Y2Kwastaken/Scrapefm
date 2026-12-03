import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Shapes
import LastfmScrape
import ".."
import "format.js" as Fmt

// The range in one card: a headline chosen by fixed rules, the sentence with its figures (both from
// the query), and six numbers. Glow: the accent (darkened) from the top-left into the card colour.
Item {
    id: banner
    property var recap: ({})
    property string profile: ""
    property bool sample: false         // fewer plays stored than Last.fm counts

    readonly property bool hasPlays: (recap.scrobbles || 0) > 0
    readonly property int radius: 16

    function hours(h) {
        return Number(h || 0).toLocaleString(Qt.locale(), "f", 1) + " h"
    }

    implicitHeight: Math.max(left.implicitHeight, stats.implicitHeight) + 40

    Shape {
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            strokeWidth: 1
            strokeColor: Theme.border
            fillGradient: RadialGradient {
                centerX: 0; centerY: 0
                focalX: 0; focalY: 0
                centerRadius: Math.max(banner.width * 0.75, 1)
                focalRadius: 0
                GradientStop { position: 0; color: Theme.recapGlow }
                GradientStop { position: 1; color: Theme.card }
            }
            PathRectangle {
                x: 0.5; y: 0.5
                width: banner.width - 1
                height: banner.height - 1
                radius: banner.radius
            }
        }
    }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 24
        anchors.rightMargin: 24
        anchors.topMargin: 20
        anchors.bottomMargin: 20
        spacing: 24

        ColumnLayout {
            id: left
            spacing: 6
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter

            Label {
                objectName: "recapLine"
                text: banner.profile + (banner.recap.spanStart > 0
                                        ? " · " + Fmt.span(banner.recap.spanStart, banner.recap.spanEnd) : "")
                      + (banner.sample ? " (stored sample)" : "")
                font.pixelSize: 12
                font.capitalization: Font.AllUppercase
                font.letterSpacing: 1.2
                font.bold: true
                color: Theme.dim
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Label {
                objectName: "recapHeadline"
                text: banner.recap.headline || ""
                font.pixelSize: 34
                font.weight: Font.ExtraBold
                color: Theme.text
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Label {
                objectName: "recapSentence"
                text: banner.recap.sentence || ""
                font.pixelSize: 14
                color: Theme.dim
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }
        }

        GridLayout {
            id: stats
            objectName: "recapStats"
            columns: 3
            rowSpacing: 14
            columnSpacing: 26
            Layout.alignment: Qt.AlignVCenter

            Repeater {
                model: [
                    { key: "scrobbles", label: "Scrobbles", value: Fmt.number(banner.recap.scrobbles || 0) },
                    { key: "artists", label: "Artists", value: Fmt.number(banner.recap.artists || 0) },
                    { key: "tracks", label: "Tracks", value: Fmt.number(banner.recap.tracks || 0) },
                    { key: "sessions", label: "Sessions", value: Fmt.number(banner.recap.sessions || 0) },
                    { key: "longest", label: "Longest session", value: banner.hasPlays ? banner.hours(banner.recap.longestHours) : "–" },
                    { key: "onePlay", label: "One-play artists", value: Fmt.number(banner.recap.onePlayArtists || 0) }
                ]
                ColumnLayout {
                    required property var modelData
                    objectName: "recap_" + modelData.key
                    spacing: 0
                    Label {
                        objectName: "statValue"
                        text: parent.modelData.value
                        font.pixelSize: 26
                        font.weight: Font.ExtraBold
                        color: Theme.text
                    }
                    Label {
                        text: parent.modelData.label
                        font.pixelSize: 12
                        color: Theme.dim
                    }
                }
            }
        }
    }
}
