import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// The current run: title, status, who runs it (or why it halted), progress, stored / total scrobbles.
Card {
    id: card
    implicitHeight: (Collection.runId > 0 ? content.implicitHeight : empty.implicitHeight) + 2 * Theme.cardPadding

    readonly property bool resumable: ["paused", "stopped", "failed"].indexOf(Collection.runStatus) >= 0
    readonly property bool totalKnown: Collection.totalScrobbles > 0
    readonly property real fraction: totalKnown
                                     ? Math.min(1, Math.max(0, Collection.storedScrobbles) / Collection.totalScrobbles) : 0

    function firstLine(text) {
        return text.trim().split("\n")[0].trim()
    }
    function number(n) {
        return Number(n).toLocaleString(Qt.locale(), "f", 0)
    }
    // "in this app", "in PID n (CLI)", or why the run halted.
    function ownerText() {
        if (Collection.owner === "app")
            return Collection.state === "stopping" ? "in this app, stopping after this page" : "in this app"
        if (Collection.owner === "other")
            return "in PID " + Collection.otherPid + " (CLI)"
        var reason = Collection.pauseReason
        switch (Collection.runStatus) {
        case "paused":
            if (Collection.pauseKind === "captcha")
                return "paused: CAPTCHA"
            if (Collection.pauseKind === "login")
                return "paused: login needed"
            if (Collection.pauseKind === "budget")
                return reason
            return "paused: " + firstLine(Collection.pauseKind !== "" ? reason.replace(Collection.pauseKind + ": ", "")
                                                                      : reason)
        case "stopped":
            return reason !== "" ? "stopped: " + firstLine(reason) : "stopped"
        case "failed":
            return "failed: " + firstLine(Collection.runError)
        case "running":
            return "interrupted"            // left running by a process that died
        default:
            return ""
        }
    }
    // "12.4 pages/min · about 2 h 10 min left" (left: until stored reaches the profile's total).
    function paceText() {
        var rate = Collection.pagesPerMin
        var text = rate.toLocaleString(Qt.locale(), "f", rate < 10 ? 1 : 0) + " pages/min"
        var eta = Collection.etaSeconds
        if (eta >= 0) {
            var m = Math.max(1, Math.round(eta / 60))
            text += " · about " + (m < 60 ? m + " min" : Math.floor(m / 60) + " h "
                                  + (m % 60 < 10 ? "0" : "") + m % 60 + " min") + " left"
        }
        return text
    }
    function progressText() {
        var n = Collection.stepCount
        var pages = Collection.pagesFetched
        var text = "Step " + Math.min(Collection.stepIndex + 1, n) + "/" + n
                   + (Collection.currentStep !== "" ? " " + Collection.currentStep : "")
                   + " · " + number(pages) + (pages === 1 ? " page" : " pages") + " this run"
        return resumable ? text + " · resumable" : text
    }

    Label {
        id: empty
        objectName: "noRunsLabel"
        visible: Collection.runId === 0
        anchors.left: parent.left
        anchors.right: parent.right
        text: Collection.ready ? "No runs yet. Pick or add a profile and press Start." : "Loading…"
        color: Theme.dim
    }

    ColumnLayout {
        id: content
        visible: Collection.runId > 0
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Theme.unit

        RowLayout {
            spacing: Theme.unit + 4
            Layout.fillWidth: true

            Label {
                objectName: "runTitle"
                text: "Run #" + Collection.runId
                font.pixelSize: 17
                font.bold: true
                color: Theme.text
            }
            StatusPill {
                objectName: "runPill"
                status: Collection.runStatus
            }
            Label {
                objectName: "runMeta"
                text: [Collection.username, Collection.mode, card.ownerText()].filter(s => s !== "").join(" · ")
                color: Theme.dim
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
        }
        Label {
            objectName: "progressLabel"
            text: card.progressText()
            color: Theme.text
        }
        Label {
            objectName: "paceLabel"
            visible: Collection.pagesPerMin > 0
            text: card.paceText()
            color: Theme.dim
        }
        RowLayout {
            spacing: Theme.unit + 4
            Layout.fillWidth: true

            Label {
                objectName: "storedLabel"
                text: "Stored " + card.number(Math.max(0, Collection.storedScrobbles))
                      + (card.totalKnown ? " / " + card.number(Collection.totalScrobbles) : "") + " scrobbles"
                color: Theme.text
            }
            Rectangle {
                objectName: "storedBar"
                visible: card.totalKnown
                implicitHeight: 8
                radius: 4
                color: Theme.raised
                Layout.fillWidth: true

                Rectangle {
                    width: parent.width * card.fraction
                    height: parent.height
                    radius: parent.radius
                    color: Theme.accent
                }
            }
            Label {
                objectName: "storedPercent"
                visible: card.totalKnown
                text: (card.fraction >= 1 ? "100" : (Math.floor(card.fraction * 1000) / 10).toFixed(1)) + " %"
                color: Theme.dim
            }
            Item {
                visible: !card.totalKnown
                Layout.fillWidth: true
            }
        }
    }
}
