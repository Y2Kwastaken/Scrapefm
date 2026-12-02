import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import "components"

// Collection screen, minimal (Phase 2a): banners, status card, recent runs and the event log.
// TODO(Phase 3): start / stop / resume controls (Collection.start, .stop, .resume exist already).
Item {
    id: page
    property double now: Date.now()       // from the window's ticking clock

    readonly property bool coolingDown: Collection.cooldownUntil > now

    function clock(ms) {
        return new Date(ms).toLocaleTimeString(Qt.locale(), "HH:mm")
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: Theme.windowMargin
        spacing: Theme.cardPadding

        StatusBanner {
            objectName: "cooldownBanner"
            Layout.fillWidth: true
            visible: page.coolingDown
            tone: "warn"
            text: "CAPTCHA cooldown: collection can start again at " + page.clock(Collection.cooldownUntil)
                  + " (" + Theme.countdown(Collection.cooldownUntil - page.now) + " left)."
        }
        StatusBanner {
            objectName: "busyBanner"
            Layout.fillWidth: true
            visible: Collection.owner === "other"
            tone: "warn"
            text: "Another process (PID " + Collection.otherPid + ") is collecting. Its progress shows here; "
                  + "collection controls stay disabled until it ends."
        }
        StatusBanner {
            objectName: "errorBanner"
            Layout.fillWidth: true
            visible: Collection.lastError !== ""
            tone: "err"
            text: Collection.lastError
        }

        Card {
            objectName: "statusCard"
            Layout.fillWidth: true
            Layout.preferredHeight: status.implicitHeight + 2 * Theme.cardPadding

            ColumnLayout {
                id: status
                anchors.fill: parent
                spacing: Theme.unit

                RowLayout {
                    spacing: Theme.cardPadding
                    Layout.fillWidth: true

                    Label {
                        objectName: "runTitle"
                        text: Collection.runId > 0 ? "Run #" + Collection.runId : "No runs yet"
                        font.pixelSize: 18
                        font.bold: true
                        color: Theme.text
                    }
                    StatusPill { status: Collection.runStatus }
                    Item { Layout.fillWidth: true }
                    Label {
                        objectName: "ownerLabel"
                        text: Collection.owner === "app" ? "in this app"
                              : Collection.owner === "other" ? "in PID " + Collection.otherPid : ""
                        color: Theme.accentText
                    }
                }
                Label {
                    visible: Collection.runId > 0
                    text: Collection.username + " · " + Collection.mode
                    color: Theme.dim
                }
                RowLayout {
                    visible: Collection.runId > 0
                    spacing: 3 * Theme.unit
                    Layout.fillWidth: true

                    Label {
                        text: Collection.currentStep !== ""
                              ? "Step " + Math.min(Collection.stepIndex + 1, Collection.stepCount) + "/"
                                + Collection.stepCount + ": " + Collection.currentStep
                              : Collection.stepCount + " steps"
                        color: Theme.text
                    }
                    Label {
                        text: "Pages: " + Collection.pagesFetched
                        color: Theme.text
                    }
                    Label {
                        text: Collection.storedScrobbles >= 0
                              ? "Stored scrobbles: " + Collection.storedScrobbles.toLocaleString(Qt.locale(), "f", 0)
                              : ""
                        color: Theme.text
                    }
                }
                Label {
                    visible: text !== ""
                    text: Collection.runError !== "" ? Collection.runError.split("\n")[0] : Collection.pauseReason
                    color: Collection.runError !== "" ? Theme.err : Theme.warn
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
            }
        }

        RowLayout {
            spacing: Theme.cardPadding
            Layout.fillWidth: true
            Layout.fillHeight: true

            Card {
                Layout.fillHeight: true
                Layout.fillWidth: true
                Layout.preferredWidth: 2

                ColumnLayout {
                    anchors.fill: parent
                    spacing: Theme.unit

                    Label {
                        text: "Recent runs"
                        font.bold: true
                        color: Theme.text
                    }
                    ListView {
                        objectName: "runsList"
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
                            required property string started
                            width: ListView.view.width
                            height: Theme.rowHeight

                            RowLayout {
                                anchors.fill: parent
                                spacing: Theme.unit

                                Label {
                                    text: "#" + runRow.runId
                                    color: Theme.text
                                    Layout.preferredWidth: 4 * Theme.unit + 6
                                }
                                StatusPill { status: runRow.status }
                                Label {
                                    text: runRow.username + " · " + runRow.mode + " · " + runRow.pages + " pages"
                                    color: Theme.text
                                    elide: Text.ElideRight
                                    Layout.fillWidth: true
                                }
                                Label {
                                    text: runRow.started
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
                }
            }

            Card {
                Layout.fillHeight: true
                Layout.fillWidth: true
                Layout.preferredWidth: 3

                ColumnLayout {
                    anchors.fill: parent
                    spacing: Theme.unit

                    Label {
                        text: "Events"
                        font.bold: true
                        color: Theme.text
                    }
                    ListView {
                        id: eventList
                        objectName: "eventsList"
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        model: Collection.events
                        ScrollBar.vertical: ScrollBar {}
                        onCountChanged: positionViewAtEnd()

                        delegate: Label {
                            required property string at
                            required property string level
                            required property string kind
                            required property string message
                            width: ListView.view.width
                            height: 4 * Theme.unit
                            verticalAlignment: Text.AlignVCenter
                            elide: Text.ElideRight
                            font.family: Theme.monoFamily
                            font.pixelSize: 12
                            text: at.slice(11) + "  " + kind + "  " + message
                            color: level === "error" ? Theme.err : level === "warning" ? Theme.warn
                                 : level === "debug" ? Theme.dim : Theme.text
                        }
                    }
                }
            }
        }
    }
}
