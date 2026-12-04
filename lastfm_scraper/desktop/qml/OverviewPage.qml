import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import "components"

// Overview: profile and range, the top artist, six numbers, the timeline, the listening clock and
// the top five artists and tracks. Data comes from Overview (queried on the backend thread the
// first time this page is on screen); images arrive later and replace the monograms.
Item {
    id: page

    readonly property var buckets: ["day", "week", "month", "year"]
    readonly property bool onScreen: visible && Window.window !== null && Window.window.visible
    onOnScreenChanged: Overview.setShown(onScreen)
    Component.onCompleted: Overview.setShown(onScreen)

    function number(n) {
        return Number(n).toLocaleString(Qt.locale(), "f", 0)
    }

    // No profile in the database yet.
    Card {
        objectName: "overviewEmpty"
        visible: Overview.profiles.length === 0
        anchors.centerIn: parent
        width: Math.min(page.width - 2 * Theme.windowMargin, 440)
        height: emptyText.implicitHeight + 2 * Theme.cardPadding
        Label {
            id: emptyText
            anchors.left: parent.left
            anchors.right: parent.right
            text: "No listening data yet. Collect a profile on the Collection screen."
            color: Theme.dim
            wrapMode: Text.Wrap
            horizontalAlignment: Text.AlignHCenter
        }
    }

    ScrollView {
        id: scroll
        objectName: "overviewScroll"
        visible: Overview.profiles.length > 0
        anchors.fill: parent
        contentWidth: availableWidth
        contentHeight: content.implicitHeight + 32
        clip: true

        // The whole scrolled area, margins included, so the wheel handler sees every wheel event.
        Item {
            implicitWidth: scroll.availableWidth
            implicitHeight: scroll.contentHeight
            WheelScroll { flickable: scroll.contentItem }

            ColumnLayout {
                id: content
                x: 18
                y: 16
                width: scroll.availableWidth - 36
                spacing: Theme.cardPadding

                // ---- 1. filters
                SelectionBar {
                    id: filters
                    prefix: "overview"
                    loading: Overview.loading
                    Layout.fillWidth: true
                }

                StatusBanner {
                    objectName: "overviewError"
                    visible: Overview.error !== ""
                    tone: "err"
                    text: "Could not load the overview: " + Overview.error
                    Layout.fillWidth: true
                }

                // ---- 2. hero + tiles (1.25fr | 1fr)
                Item {
                    id: heroRow
                    Layout.fillWidth: true
                    implicitHeight: 154
                    readonly property real heroWidth: (width - Theme.cardPadding) * 1.25 / 2.25

                    HeroBanner {
                        objectName: "heroBanner"
                        width: heroRow.heroWidth
                        height: parent.height
                        name: Overview.heroName
                        image: Overview.heroImage
                        plays: Overview.heroPlays
                        share: Overview.heroShare
                        track: Overview.heroTrack
                        trackPlays: Overview.heroTrackPlays
                        rangeLabel: filters.rangeName
                    }
                    GridLayout {
                        x: heroRow.heroWidth + Theme.cardPadding
                        width: heroRow.width - x
                        height: parent.height
                        columns: 3
                        rowSpacing: Theme.cardPadding
                        columnSpacing: Theme.cardPadding

                        StatTile {
                            objectName: "tileScrobbles"
                            label: "Scrobbles"
                            value: page.number(Overview.scrobbles)
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.preferredWidth: 1
                        }
                        StatTile {
                            objectName: "tileArtists"
                            label: "Artists"
                            value: page.number(Overview.artistCount)
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.preferredWidth: 1
                        }
                        StatTile {
                            objectName: "tileAlbums"
                            label: "Albums"
                            value: page.number(Overview.albumCount)
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.preferredWidth: 1
                        }
                        StatTile {
                            objectName: "tileTracks"
                            label: "Tracks"
                            value: page.number(Overview.trackCount)
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.preferredWidth: 1
                        }
                        StatTile {
                            objectName: "tileDaily"
                            label: "Daily average"
                            value: Overview.dailyAverage < 0 ? "–"
                                   : Overview.dailyAverage.toLocaleString(Qt.locale(), "f", Overview.dailyAverage < 100 ? 1 : 0)
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.preferredWidth: 1
                        }
                        StatTile {
                            objectName: "tileCoverage"
                            label: "Coverage"
                            value: Overview.coverage < 0 ? "–"
                                   : Math.min(100, Overview.coverage).toLocaleString(Qt.locale(), "f", 1) + " %"
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.preferredWidth: 1
                        }
                    }
                }

                // ---- 2b. all-time milestones ("All stored" only)
                RowLayout {
                    id: milestonesRow
                    objectName: "milestonesRow"
                    readonly property var m: Overview.milestones
                    visible: Overview.range === "all" && m.busiestYear !== undefined
                    spacing: Theme.cardPadding
                    Layout.fillWidth: true
                    Layout.preferredHeight: 84          // the tiles have no height of their own

                    function day(ms) {
                        return new Date(ms).toLocaleDateString(Qt.locale(), "d MMM yyyy")
                    }

                    StatTile {
                        objectName: "milestoneFirst"
                        label: "Scrobbling since"
                        value: milestonesRow.visible ? new Date(milestonesRow.m.first).toLocaleDateString(Qt.locale(), "MMM yyyy") : ""
                        detail: milestonesRow.visible ? milestonesRow.m.years + (milestonesRow.m.years === 1 ? " year" : " years") + " with plays" : ""
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.preferredWidth: 1
                    }
                    StatTile {
                        objectName: "milestoneYear"
                        label: "Busiest year"
                        value: milestonesRow.visible ? String(milestonesRow.m.busiestYear) : ""
                        detail: milestonesRow.visible ? page.number(milestonesRow.m.busiestYearPlays) + " plays" : ""
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.preferredWidth: 1
                    }
                    StatTile {
                        objectName: "milestoneDay"
                        label: "Busiest day"
                        value: milestonesRow.visible ? milestonesRow.day(milestonesRow.m.busiestDay) : ""
                        detail: milestonesRow.visible ? page.number(milestonesRow.m.busiestDayPlays) + " plays" : ""
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.preferredWidth: 1
                    }
                    StatTile {
                        objectName: "milestoneStreak"
                        label: "Longest streak"
                        value: milestonesRow.visible ? page.number(milestonesRow.m.streakDays) + (milestonesRow.m.streakDays === 1 ? " day" : " days") : ""
                        detail: milestonesRow.visible ? "ended " + milestonesRow.day(milestonesRow.m.streakEnd) : ""
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.preferredWidth: 1
                    }
                    StatTile {
                        objectName: "milestoneLoyal"
                        label: "Most loyal artist"
                        value: milestonesRow.visible ? milestonesRow.m.loyalArtist : ""
                        detail: milestonesRow.visible ? "played in " + milestonesRow.m.loyalArtistYears + " of "
                                                        + milestonesRow.m.years + " years" : ""
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.preferredWidth: 1
                    }
                }

                // ---- 2c. on this day in earlier years ("All stored" only)
                Card {
                    objectName: "onThisDayCard"
                    visible: Overview.range === "all" && Overview.onThisDay.length > 0
                    Layout.fillWidth: true
                    implicitHeight: onThisDayColumn.implicitHeight + 2 * Theme.cardPadding
                    ColumnLayout {
                        id: onThisDayColumn
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.top: parent.top
                        spacing: Theme.unit + 2
                        Label {
                            text: "On this day · " + new Date().toLocaleDateString(Qt.locale(), "d MMMM")
                            font.bold: true
                            color: Theme.text
                        }
                        StoryList {
                            prefix: "onThisDay"
                            rows: Overview.onThisDay
                            Layout.fillWidth: true
                        }
                    }
                }

                // ---- 3. timeline
                Card {
                    objectName: "timelineCard"
                    Layout.fillWidth: true
                    implicitHeight: 236

                    ColumnLayout {
                        anchors.fill: parent
                        spacing: Theme.unit

                        RowLayout {
                            Layout.fillWidth: true
                            Label {
                                text: "Scrobbles per " + Overview.bucket
                                font.bold: true
                                color: Theme.text
                                Layout.fillWidth: true
                            }
                            Row {
                                spacing: 2
                                ButtonGroup { id: bucketGroup }
                                Repeater {
                                    model: page.buckets
                                    SegmentButton {
                                        required property string modelData
                                        objectName: "bucket_" + modelData
                                        text: modelData
                                        implicitHeight: 28
                                        leftPadding: Theme.cardPadding
                                        rightPadding: Theme.cardPadding
                                        font.pixelSize: 12
                                        ButtonGroup.group: bucketGroup
                                        checked: Overview.bucket === modelData
                                        onClicked: Overview.setBucket(modelData)
                                    }
                                }
                            }
                        }
                        AreaChart {
                            objectName: "timelineChart"
                            points: Overview.timeline
                            bucket: Overview.bucket
                            // Outside a year range, a click opens that point's year.
                            clickable: Overview.range.charAt(0) !== "y" && Overview.years.length > 0
                            clickHint: "Click to open %1"
                            onPointClicked: index => {
                                var year = new Date(points[index].t).getFullYear()
                                if (Overview.years.indexOf(year) >= 0)
                                    Overview.setRange("y" + year)
                            }
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                        }
                    }
                }

                // ---- 4. clock | top artists | top tracks (300 px | 1fr | 1fr)
                RowLayout {
                    spacing: Theme.cardPadding
                    Layout.fillWidth: true

                    Card {
                        objectName: "clockCard"
                        Layout.preferredWidth: 300
                        Layout.fillHeight: true
                        implicitHeight: 236 + 52

                        RowLayout {
                            id: clockTitle
                            anchors.left: parent.left
                            anchors.right: parent.right
                            Label {
                                text: "Listening clock"
                                font.bold: true
                                color: Theme.text
                                Layout.fillWidth: true
                            }
                            Label {
                                text: "local time"
                                font.pixelSize: 12
                                color: Theme.dim
                            }
                        }
                        ListeningClock {
                            objectName: "listeningClock"
                            anchors.horizontalCenter: parent.horizontalCenter
                            y: clockTitle.height + Math.max(4, (parent.height - clockTitle.height - height) / 2)
                            width: 236
                            height: 236
                            counts: Overview.hours
                        }
                    }
                    TopArtistsCard {
                        objectName: "topArtistsCard"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.preferredWidth: 1
                    }
                    TopTracksCard {
                        objectName: "topTracksCard"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.preferredWidth: 1
                    }
                }
            }
        }
    }
}
