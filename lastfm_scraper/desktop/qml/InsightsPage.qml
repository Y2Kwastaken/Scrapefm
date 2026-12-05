import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import "components"

// Insights: a recap of the range, then the chart gallery (artist streams, weekly rhythm, calendar,
// album wall, discovery, longest sessions, on repeat). Same profile and range as the Overview; data
// from Insights (queried on the backend thread the first time this page is on screen).
Item {
    id: page

    readonly property bool onScreen: visible && Window.window !== null && Window.window.visible
    readonly property int gap: 14
    onOnScreenChanged: Insights.setShown(onScreen)
    Component.onCompleted: Insights.setShown(onScreen)

    // A card with a title, an optional dim note on the right, and content below.
    component ChartCard: Card {
        id: chartCard
        default property alias body: holder.data
        property string title: ""
        property string note: ""
        property real bodyHeight: 200
        padding: 16
        implicitHeight: header.implicitHeight + 12 + bodyHeight + 32
        RowLayout {
            id: header
            anchors.left: parent.left
            anchors.right: parent.right
            Label {
                text: chartCard.title
                font.bold: true
                color: Theme.text
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Label {
                text: chartCard.note
                visible: text !== ""
                font.pixelSize: 12
                color: Theme.dim
            }
        }
        Item {
            id: holder
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: header.bottom
            anchors.topMargin: 12
            anchors.bottom: parent.bottom
        }
    }

    // No profile in the database yet.
    Card {
        objectName: "insightsEmpty"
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
        objectName: "insightsScroll"
        visible: Overview.profiles.length > 0
        anchors.fill: parent
        contentWidth: availableWidth
        contentHeight: content.implicitHeight + 2 * 20
        clip: true

        // The whole scrolled area, margins included, so the wheel handler sees every wheel event.
        Item {
            implicitWidth: scroll.availableWidth
            implicitHeight: scroll.contentHeight
            WheelScroll { flickable: scroll.contentItem }

            ColumnLayout {
                id: content
                objectName: "insightsContent"
                x: 20
                y: 20
                width: scroll.availableWidth - 40
                spacing: page.gap

                SelectionBar {
                    prefix: "insights"
                    loading: Insights.loading
                    Layout.fillWidth: true
                }

                // "Save as picture": the whole page as a PNG in Pictures/Last.fm Scrape.
                RowLayout {
                    spacing: Theme.unit
                    Layout.fillWidth: true
                    visible: Insights.ready
                    Item { Layout.fillWidth: true }
                    Label {
                        id: savedLabel
                        objectName: "pictureSaved"
                        property string path: ""
                        visible: text !== ""
                        color: Theme.dim
                        font.pixelSize: 13
                        elide: Text.ElideLeft
                        Layout.maximumWidth: content.width * 0.6
                        TapHandler {
                            enabled: savedLabel.path !== ""
                            cursorShape: Qt.PointingHandCursor
                            onTapped: Qt.openUrlExternally(Insights.fileUrl(savedLabel.path))
                        }
                    }
                    FormButton {
                        objectName: "savePicture"
                        text: "Save as picture"
                        onClicked: {
                            var path = Insights.picturePath()
                            if (path === "") {
                                savedLabel.path = ""
                                savedLabel.text = "Can't create the Pictures folder."
                                return
                            }
                            savedLabel.text = "Saving…"
                            content.grabToImage(function(result) {
                                var ok = result.saveToFile(path)
                                savedLabel.path = ok ? path : ""
                                savedLabel.text = ok ? "Saved to " + path : "Couldn't save " + path
                            })
                        }
                    }
                }

                StatusBanner {
                    objectName: "insightsError"
                    visible: Insights.error !== ""
                    tone: "err"
                    text: "Could not load the insights: " + Insights.error
                    Layout.fillWidth: true
                }

                // ---- 1. recap
                RecapBanner {
                    objectName: "recapBanner"
                    recap: Insights.recap
                    profile: Overview.profile
                    sample: Overview.total > 0 && Overview.stored < Overview.total
                    Layout.fillWidth: true
                }

                // ---- 2. artist streams
                ChartCard {
                    objectName: "streamsCard"
                    title: "Artist streams"
                    note: "top five artists per " + Insights.bucket
                    bodyHeight: 250
                    Layout.fillWidth: true
                    StreamGraph {
                        objectName: "streamGraph"
                        anchors.fill: parent
                        points: Insights.streams.points
                        artists: Insights.streams.artists
                        bucket: Insights.bucket
                    }
                }

                // ---- 3. weekly rhythm (2fr) | month calendar (1fr); a year calendar (53 weeks) gets a row
                // of its own below the rhythm, or its cells would be a few pixels wide.
                GridLayout {
                    id: rhythmRow
                    readonly property bool stacked: Insights.calendar.mode === "year"
                    columns: stacked ? 1 : 2
                    columnSpacing: page.gap
                    rowSpacing: page.gap
                    Layout.fillWidth: true
                    ChartCard {
                        objectName: "punchCardCard"
                        title: "Weekly rhythm"
                        note: "local time"
                        bodyHeight: rhythmRow.stacked ? punch.implicitHeight
                                                      : Math.max(punch.implicitHeight, calendar.implicitHeight)
                        Layout.fillWidth: rhythmRow.stacked
                        Layout.preferredWidth: rhythmRow.stacked ? content.width : (content.width - page.gap) * 2 / 3
                        Layout.fillHeight: true
                        PunchCard {
                            id: punch
                            objectName: "punchCard"
                            anchors.left: parent.left
                            anchors.right: parent.right
                            height: implicitHeight
                            counts: Insights.punch
                        }
                    }
                    ChartCard {
                        objectName: "calendarCard"
                        title: "Calendar"
                        note: Insights.calendar.mode !== "year" ? ""
                              : Overview.range.charAt(0) === "y" ? Overview.range.slice(1) : "last 12 months"
                        bodyHeight: rhythmRow.stacked ? calendar.implicitHeight
                                                      : Math.max(punch.implicitHeight, calendar.implicitHeight)
                        Layout.fillWidth: rhythmRow.stacked
                        Layout.preferredWidth: rhythmRow.stacked ? content.width : (content.width - page.gap) / 3
                        Layout.fillHeight: true
                        CalendarHeatmap {
                            id: calendar
                            objectName: "calendarHeatmap"
                            anchors.left: parent.left
                            anchors.right: parent.right
                            y: Math.max(0, (parent.height - height) / 2)
                            height: implicitHeight
                            calendar: Insights.calendar
                        }
                    }
                }

                // ---- 4. album wall | discovery
                RowLayout {
                    spacing: page.gap
                    Layout.fillWidth: true
                    ChartCard {
                        objectName: "albumWallCard"
                        title: "Album wall"
                        note: "top albums by plays"
                        bodyHeight: wall.implicitHeight
                        Layout.preferredWidth: (content.width - page.gap) / 2
                        Layout.fillHeight: true
                        AlbumWall {
                            id: wall
                            objectName: "albumWall"
                            anchors.left: parent.left
                            anchors.right: parent.right
                            height: implicitHeight
                        }
                    }
                    ChartCard {
                        objectName: "discoveryCard"
                        title: "Discovery"
                        note: Insights.discovery.newTotal > 0
                              ? Number(Insights.discovery.newTotal).toLocaleString(Qt.locale(), "f", 0) + " new artists" : ""
                        bodyHeight: wall.implicitHeight
                        Layout.preferredWidth: (content.width - page.gap) / 2
                        Layout.fillHeight: true
                        DiscoveryBars {
                            objectName: "discoveryBars"
                            anchors.fill: parent
                            points: Insights.discovery.points
                            peak: Insights.discovery.peak || null
                            bucket: Insights.bucket
                        }
                    }
                }

                // ---- 5. longest sessions | on repeat
                RowLayout {
                    spacing: page.gap
                    Layout.fillWidth: true
                    ChartCard {
                        objectName: "sessionsCard"
                        title: "Longest sessions"
                        note: Insights.sessions.count > 0
                              ? Number(Insights.sessions.count).toLocaleString(Qt.locale(), "f", 0)
                                + (Insights.sessions.count === 1 ? " session" : " sessions") + ", median "
                                + Number(Insights.sessions.median).toLocaleString(Qt.locale(), "f", Insights.sessions.median % 1 ? 1 : 0)
                                + (Insights.sessions.median === 1 ? " track." : " tracks.")
                              : ""
                        bodyHeight: Math.max(sessionBars.implicitHeight, repeatRows.implicitHeight)
                        Layout.preferredWidth: (content.width - page.gap) / 2
                        Layout.fillHeight: true
                        SessionBars {
                            id: sessionBars
                            objectName: "sessionBars"
                            anchors.left: parent.left
                            anchors.right: parent.right
                            height: implicitHeight
                            sessions: Insights.sessions
                        }
                    }
                    ChartCard {
                        objectName: "repeatCard"
                        title: "On repeat"
                        note: "5+ plays in one day"
                        bodyHeight: Math.max(sessionBars.implicitHeight, repeatRows.implicitHeight)
                        Layout.preferredWidth: (content.width - page.gap) / 2
                        Layout.fillHeight: true
                        RepeatRows {
                            id: repeatRows
                            objectName: "repeatRows"
                            anchors.left: parent.left
                            anchors.right: parent.right
                        }
                    }
                }

                // ---- 6. stories: two columns; a story without enough data hides its card
                GridLayout {
                    objectName: "storiesGrid"
                    columns: 2
                    columnSpacing: page.gap
                    rowSpacing: page.gap
                    Layout.fillWidth: true
                    ChartCard {
                        objectName: "erasCard"
                        title: "Listening eras"
                        note: "months led by one artist"
                        visible: (Insights.stories.eras || []).length > 0
                        bodyHeight: erasList.implicitHeight
                        Layout.fillWidth: true
                        Layout.fillHeight: true             // both cards of a row end level
                        Layout.preferredWidth: 1
                        StoryList {
                            id: erasList
                            prefix: "eras"
                            rows: Insights.stories.eras || []
                            anchors.left: parent.left
                            anchors.right: parent.right
                        }
                    }
                    ChartCard {
                        objectName: "obsessionsCard"
                        title: "Obsessions"
                        note: "heavy for two weeks, then dropped"
                        visible: (Insights.stories.obsessions || []).length > 0
                        bodyHeight: obsessionsList.implicitHeight
                        Layout.fillWidth: true
                        Layout.fillHeight: true             // both cards of a row end level
                        Layout.preferredWidth: 1
                        StoryList {
                            id: obsessionsList
                            prefix: "obsessions"
                            rows: Insights.stories.obsessions || []
                            anchors.left: parent.left
                            anchors.right: parent.right
                        }
                    }
                    ChartCard {
                        objectName: "slowBurnersCard"
                        title: "Slow burners"
                        note: "played steadily for a year or more"
                        visible: (Insights.stories.slowBurners || []).length > 0
                        bodyHeight: slowBurnersList.implicitHeight
                        Layout.fillWidth: true
                        Layout.fillHeight: true             // both cards of a row end level
                        Layout.preferredWidth: 1
                        StoryList {
                            id: slowBurnersList
                            prefix: "slowBurners"
                            rows: Insights.stories.slowBurners || []
                            anchors.left: parent.left
                            anchors.right: parent.right
                        }
                    }
                    ChartCard {
                        objectName: "albumDepthCard"
                        title: "Your top albums, song by song"
                        note: "how many of their songs you play, and your favorite"
                        visible: (Insights.stories.albumDepth || []).length > 0
                        bodyHeight: albumDepthList.implicitHeight
                        Layout.fillWidth: true
                        Layout.fillHeight: true             // both cards of a row end level
                        Layout.preferredWidth: 1
                        StoryList {
                            id: albumDepthList
                            prefix: "albumDepth"
                            rows: Insights.stories.albumDepth || []
                            anchors.left: parent.left
                            anchors.right: parent.right
                        }
                    }
                    ChartCard {
                        objectName: "hooksCard"
                        title: "When they hooked you"
                        note: "first 50 plays within a month"
                        visible: (Insights.stories.hooks || []).length > 0
                        bodyHeight: hooksList.implicitHeight
                        Layout.fillWidth: true
                        Layout.fillHeight: true             // both cards of a row end level
                        Layout.preferredWidth: 1
                        StoryList {
                            id: hooksList
                            prefix: "hooks"
                            rows: Insights.stories.hooks || []
                            anchors.left: parent.left
                            anchors.right: parent.right
                        }
                    }
                    ChartCard {
                        objectName: "forgottenCard"
                        title: "Forgotten favorites"
                        note: "100+ plays, none in the last year"
                        visible: (Insights.stories.forgotten || []).length > 0
                        bodyHeight: forgottenList.implicitHeight
                        Layout.fillWidth: true
                        Layout.fillHeight: true             // both cards of a row end level
                        Layout.preferredWidth: 1
                        StoryList {
                            id: forgottenList
                            prefix: "forgotten"
                            rows: Insights.stories.forgotten || []
                            anchors.left: parent.left
                            anchors.right: parent.right
                        }
                    }
                    ChartCard {
                        objectName: "habitsCard"
                        title: "Habits by year"
                        note: "all time, local time"
                        visible: (Insights.stories.habits || []).length > 0
                        bodyHeight: habitsList.implicitHeight
                        Layout.fillWidth: true
                        Layout.fillHeight: true             // both cards of a row end level
                        Layout.preferredWidth: 1
                        Layout.columnSpan: 2                // the last card: the grid's full width
                        StoryList {
                            id: habitsList
                            prefix: "habits"
                            rows: Insights.stories.habits || []
                            anchors.left: parent.left
                            anchors.right: parent.right
                        }
                    }
                }
            }
        }
    }
}
