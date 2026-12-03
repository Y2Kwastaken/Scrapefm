import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import "components"

// Collection screen: start form, banners, current run, recent runs | event log.
Item {
    id: page
    property double now: Date.now()       // from the window's ticking clock
    signal settingsRequested()            // the cooldown banner's "Settings…": the window opens the dialog

    readonly property bool coolingDown: Collection.cooldownUntil > now

    function clock(ms) {
        return new Date(ms).toLocaleTimeString(Qt.locale(), "HH:mm")
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: Theme.windowMargin
        spacing: Theme.cardPadding

        StartCard {
            objectName: "startCard"
            Layout.fillWidth: true
            Layout.preferredHeight: implicitHeight
        }
        StatusBanner {
            objectName: "busyBanner"
            Layout.fillWidth: true
            visible: Collection.owner === "other"
            tone: "neutral"
            text: "Collecting in another process (PID " + Collection.otherPid + "): run #" + Collection.runId
                  + ". Start, Stop and Resume are disabled here; progress still updates."
        }
        StatusBanner {
            objectName: "profileBanner"
            Layout.fillWidth: true
            visible: Collection.profileInUse
            tone: "neutral"
            text: "The scraper's browser profile is open (manual login?). Close that window to collect."
        }
        StatusBanner {
            objectName: "cooldownBanner"
            Layout.fillWidth: true
            visible: page.coolingDown
            tone: "warn"
            text: "CAPTCHA cooldown " + Theme.countdown(Collection.cooldownUntil - page.now) + " left (until "
                  + page.clock(Collection.cooldownUntil) + "). Start and Resume are disabled until then; "
                  + (ScrapingSettings.automationValues.auto_resume && Collection.pauseKind === "captcha"
                     ? "run #" + Collection.runId + " resumes automatically when it ends."
                     : "nothing resumes automatically.")
            action: "Settings…"
            onActionClicked: page.settingsRequested()
        }
        StatusBanner {
            objectName: "errorBanner"
            Layout.fillWidth: true
            visible: Collection.lastError !== ""
            tone: "err"
            text: Collection.lastError
        }
        RunCard {
            objectName: "statusCard"
            Layout.fillWidth: true
            Layout.preferredHeight: implicitHeight
        }
        RowLayout {
            spacing: Theme.cardPadding
            Layout.fillWidth: true
            Layout.fillHeight: true

            RunsCard {
                Layout.preferredWidth: 380
                Layout.fillHeight: true
            }
            EventsCard {
                Layout.fillWidth: true
                Layout.fillHeight: true
            }
        }
    }
}
