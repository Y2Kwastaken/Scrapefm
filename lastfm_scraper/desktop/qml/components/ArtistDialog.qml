import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// The artist page: everything about one artist in the shown profile's stored plays (all time).
// Opened from a list's click or menu, or from search (Explore.openArtist).
Dialog {
    id: dialog
    objectName: "artistDialog"
    readonly property var a: Explore.artist
    readonly property bool ready: a.name !== undefined
    title: ready ? a.name : "Artist"
    parent: Overlay.overlay
    anchors.centerIn: parent
    modal: true
    standardButtons: Dialog.Close
    Overlay.modal: Rectangle { color: Theme.scrim }
    width: Math.min(920, parent ? parent.width - 2 * Theme.windowMargin : 920)
    height: Math.min(780, parent ? parent.height - 2 * Theme.windowMargin : 780)

    function number(n) { return Number(n).toLocaleString(Qt.locale(), "f", 0) }
    function day(ms) { return new Date(ms).toLocaleDateString(Qt.locale(), "d MMM yyyy") }

    ScrollView {
        id: scroller
        anchors.fill: parent
        contentWidth: availableWidth
        clip: true

        ColumnLayout {
            width: scroller.availableWidth
            WheelScroll { flickable: scroller.contentItem }
            spacing: Theme.cardPadding

            Label {
                objectName: "artistLoading"
                visible: Explore.artistLoading
                text: "Loading…"
                color: Theme.dim
            }
            Label {
                objectName: "artistError"
                visible: !Explore.artistLoading && (dialog.a.error || "") !== ""
                text: dialog.a.error || ""
                color: Theme.dim
            }

            RowLayout {
                visible: dialog.ready
                spacing: Theme.cardPadding
                Layout.fillWidth: true
                Artwork {
                    width: 84
                    height: 84
                    radius: 42
                    source: Explore.artistImage
                    name: dialog.ready ? dialog.a.name : ""
                }
                ColumnLayout {
                    spacing: 2
                    Layout.fillWidth: true
                    Label {
                        objectName: "artistName"
                        text: dialog.ready ? dialog.a.name : ""
                        font.pixelSize: 24
                        font.bold: true
                        color: Theme.text
                        elide: Text.ElideRight
                        Layout.fillWidth: true
                    }
                    Label {
                        objectName: "artistSummary"
                        text: dialog.ready ? "#" + dialog.a.rank + " of " + dialog.number(dialog.a.artists) + " artists · "
                                             + dialog.number(dialog.a.plays) + " plays · "
                                             + dialog.a.share.toFixed(1) + " % of everything" : ""
                        color: Theme.dim
                        Layout.fillWidth: true
                        elide: Text.ElideRight
                    }
                }
                FormButton {
                    objectName: "artistHide"
                    text: Overview.hiddenArtists.indexOf(dialog.ready ? dialog.a.name : "") >= 0 ? "Hidden" : "Hide from stats"
                    enabled: dialog.ready && text !== "Hidden"
                    onClicked: Overview.hideArtist(dialog.a.name)
                }
            }

            RowLayout {
                visible: dialog.ready
                spacing: Theme.cardPadding
                Layout.fillWidth: true
                StatTile {
                    label: "First play"
                    value: dialog.ready ? dialog.day(dialog.a.first) : ""
                    detail: dialog.ready ? "last " + dialog.day(dialog.a.last) : ""
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                }
                StatTile {
                    objectName: "artistBestDay"
                    label: "Best day"
                    value: dialog.ready ? dialog.day(dialog.a.bestDay) : ""
                    detail: dialog.ready ? dialog.number(dialog.a.bestDayPlays) + " plays" : ""
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                }
                StatTile {
                    label: "Best year"
                    value: dialog.ready ? String(dialog.a.bestYear) : ""
                    detail: dialog.ready ? dialog.number(dialog.a.bestYearPlays) + " plays" : ""
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                }
                StatTile {
                    label: "Days with plays"
                    value: dialog.ready ? dialog.number(dialog.a.activeDays) : ""
                    detail: dialog.ready ? dialog.number(dialog.a.tracks) + " tracks · " + dialog.a.nightPct + " % at night" : ""
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                }
            }

            Card {
                visible: dialog.ready
                Layout.fillWidth: true
                implicitHeight: 220
                ColumnLayout {
                    anchors.fill: parent
                    Label {
                        text: "Plays per " + (dialog.ready ? dialog.a.bucket : "month")
                        font.bold: true
                        color: Theme.text
                    }
                    AreaChart {
                        objectName: "artistChart"
                        points: dialog.ready ? dialog.a.timeline : []
                        bucket: dialog.ready ? dialog.a.bucket : "month"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                    }
                }
            }

            RowLayout {
                visible: dialog.ready
                spacing: Theme.cardPadding
                Layout.fillWidth: true
                Card {
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    Layout.alignment: Qt.AlignTop
                    implicitHeight: tracksColumn.implicitHeight + 2 * Theme.cardPadding
                    ColumnLayout {
                        id: tracksColumn
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        Label { text: "Top tracks"; font.bold: true; color: Theme.text }
                        StoryList {
                            prefix: "artistTracks"
                            rows: dialog.ready ? dialog.a.topTracks : []
                            opensArtist: false
                            Layout.fillWidth: true
                        }
                    }
                }
                Card {
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    Layout.alignment: Qt.AlignTop
                    implicitHeight: albumsColumn.implicitHeight + 2 * Theme.cardPadding
                    ColumnLayout {
                        id: albumsColumn
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        Label { text: "Top albums"; font.bold: true; color: Theme.text }
                        StoryList {
                            prefix: "artistAlbums"
                            rows: dialog.ready ? dialog.a.topAlbums : []
                            opensArtist: false
                            Layout.fillWidth: true
                        }
                    }
                }
            }
        }
    }
}
