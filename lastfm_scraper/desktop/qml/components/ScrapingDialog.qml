import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// "Scraping settings…": the app's own pacing, cooldown and retry values (QSettings, never .env).
// Python validates (ScrapingSettings.check) on every edit; Save stays off while anything is invalid.
// Saved values apply to the next run started or resumed here; the cooldown applies at once.
Dialog {
    id: dialog
    objectName: "scrapingDialog"
    title: "Scraping settings"
    parent: Overlay.overlay
    anchors.centerIn: parent
    modal: true
    // Fusion's own modal backdrop is nearly invisible: dim the window behind the dialog.
    Overlay.modal: Rectangle {
        objectName: "modalScrim"
        color: Theme.scrim
    }
    width: Math.min(740, parent ? parent.width - 2 * Theme.windowMargin : 740)
    height: Math.min(implicitHeight, parent ? parent.height - 2 * Theme.windowMargin : implicitHeight)

    property double now: Date.now()       // from the window's ticking clock
    readonly property int labelWidth: 230   // the columns: label | input(s) | unit | default and help
    readonly property int inputsWidth: 150
    readonly property int unitWidth: 96
    readonly property var info: ScrapingSettings.fields
    readonly property bool coolingDown: Collection.cooldownUntil > now
    readonly property var verdict: ScrapingSettings.check(texts())

    function texts() {
        return {
            "min_delay": minDelay.text, "max_delay": maxDelay.text, "captcha_cooldown": cooldownRow.text,
            "fetch_retries": retriesRow.text, "fetch_retry_backoff": retryBackoffRow.text,
            "unavailable_backoff": unavailableRow.text, "challenge_timeout": challengeTimeoutRow.text,
            "challenge_retries": challengeRetriesRow.text,
            "auto_resume": autoResume.checked, "sync_hours": syncHours.text
        }
    }

    function load() {
        var v = ScrapingSettings.values
        minDelay.text = v.min_delay
        maxDelay.text = v.max_delay
        cooldownRow.text = v.captcha_cooldown
        retriesRow.text = v.fetch_retries
        retryBackoffRow.text = v.fetch_retry_backoff
        unavailableRow.text = v.unavailable_backoff
        challengeTimeoutRow.text = v.challenge_timeout
        challengeRetriesRow.text = v.challenge_retries
        autoResume.checked = ScrapingSettings.automationValues.auto_resume
        syncHours.text = ScrapingSettings.automationValues.sync_hours
    }

    onAboutToShow: {
        load()
        advancedToggle.checked = false
    }
    onAccepted: ScrapingSettings.save(texts())
    onReset: {
        ScrapingSettings.reset()
        load()
    }

    // One number input; red text while Python calls it invalid.
    component NumberField: TextField {
        required property string key
        property var invalid: []
        objectName: "field_" + key
        implicitHeight: Theme.buttonHeight
        Layout.preferredWidth: 68
        horizontalAlignment: TextInput.AlignRight
        inputMethodHints: Qt.ImhFormattedNumbersOnly
        selectByMouse: true
        color: invalid.indexOf(key) >= 0 ? Theme.err : Theme.text
    }

    // Label | input(s) | unit | default and help.
    component FieldRow: RowLayout {
        id: row
        required property string key
        readonly property var info: ScrapingSettings.fields[key]
        property var invalid: []
        property alias text: input.text
        spacing: Theme.unit + 2
        Layout.fillWidth: true

        Label {
            text: row.info.label
            color: Theme.text
            wrapMode: Text.Wrap
            Layout.minimumWidth: dialog.labelWidth
            Layout.maximumWidth: dialog.labelWidth
        }
        RowLayout {
            spacing: Theme.unit
            Layout.minimumWidth: dialog.inputsWidth
            Layout.maximumWidth: dialog.inputsWidth
            NumberField {
                id: input
                key: row.key
                invalid: row.invalid
            }
        }
        Label {
            objectName: "unit_" + row.key
            text: row.info.unit
            color: Theme.dim
            wrapMode: Text.Wrap
            Layout.minimumWidth: dialog.unitWidth
            Layout.maximumWidth: dialog.unitWidth
        }
        Label {
            objectName: "hint_" + row.key
            text: row.info.hint
            color: Theme.dim
            font.pixelSize: 12
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }
    }

    ScrollView {
        id: scroll
        anchors.fill: parent
        contentWidth: availableWidth
        clip: true

        ColumnLayout {
            width: scroll.availableWidth
            WheelScroll { flickable: scroll.contentItem }
            spacing: Theme.unit + 2

            Label {
                text: "Applies to collections started in this app. The command line and serve use .env only."
                color: Theme.dim
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }
            Label {
                objectName: "scrapingRunNote"
                visible: Collection.owner !== "none"
                text: Collection.owner === "app"
                      ? "Run #" + Collection.runId + " is collecting and keeps its settings: changes apply to the "
                        + "next run started or resumed. A new cooldown length applies at once."
                      : "Run #" + Collection.runId + " is collecting in another process (PID " + Collection.otherPid
                        + "), which uses .env."
                color: Theme.text
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }

            // The two delays share a row.
            RowLayout {
                spacing: Theme.unit + 2
                Layout.fillWidth: true
                Layout.topMargin: Theme.unit

                Label {
                    objectName: "delaysLabel"
                    text: "Delay between pages: min – max"
                    color: Theme.text
                    wrapMode: Text.Wrap
                    Layout.minimumWidth: dialog.labelWidth
                    Layout.maximumWidth: dialog.labelWidth
                }
                RowLayout {
                    spacing: Theme.unit
                    Layout.minimumWidth: dialog.inputsWidth
                    Layout.maximumWidth: dialog.inputsWidth
                    NumberField {
                        id: minDelay
                        key: "min_delay"
                        invalid: dialog.verdict.invalid
                        Layout.preferredWidth: 60
                    }
                    Label {
                        text: "–"
                        color: Theme.dim
                    }
                    NumberField {
                        id: maxDelay
                        key: "max_delay"
                        invalid: dialog.verdict.invalid
                        Layout.preferredWidth: 60
                    }
                }
                Label {
                    text: "s"
                    color: Theme.dim
                    Layout.minimumWidth: dialog.unitWidth
                    Layout.maximumWidth: dialog.unitWidth
                }
                Label {
                    objectName: "hint_delays"
                    text: dialog.info.min_delay.hint
                    color: Theme.dim
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }
            }
            FieldRow {
                id: cooldownRow
                key: "captcha_cooldown"
                invalid: dialog.verdict.invalid
            }
            RowLayout {
                objectName: "cooldownActiveRow"
                visible: dialog.coolingDown
                spacing: Theme.unit + 2
                Layout.fillWidth: true
                Layout.leftMargin: dialog.labelWidth + Theme.unit + 2

                Label {
                    objectName: "cooldownActiveLabel"
                    text: "Cooldown " + Theme.countdown(Collection.cooldownUntil - dialog.now)
                          + " left. A new length applies to it at once."
                    color: Theme.warn
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }
                FormButton {
                    objectName: "endCooldownButton"
                    text: "End cooldown now…"
                    look: "outline"
                    tone: Theme.err
                    onClicked: endConfirm.open()
                }
            }
            FieldRow {
                id: retriesRow
                key: "fetch_retries"
                invalid: dialog.verdict.invalid
            }
            FieldRow {
                id: retryBackoffRow
                key: "fetch_retry_backoff"
                invalid: dialog.verdict.invalid
            }
            FieldRow {
                id: unavailableRow
                key: "unavailable_backoff"
                invalid: dialog.verdict.invalid
            }

            ToolButton {
                id: advancedToggle
                objectName: "advancedToggle"
                text: (checked ? "▾" : "▸") + " Advanced"
                checkable: true
            }
            ColumnLayout {
                objectName: "advancedSection"
                visible: advancedToggle.checked
                spacing: Theme.unit + 2
                Layout.fillWidth: true

                FieldRow {
                    id: challengeTimeoutRow
                    key: "challenge_timeout"
                    invalid: dialog.verdict.invalid
                }
                FieldRow {
                    id: challengeRetriesRow
                    key: "challenge_retries"
                    invalid: dialog.verdict.invalid
                }
            }

            // ---- automation: both off by default
            Label {
                text: "Automation"
                color: Theme.text
                font.bold: true
                Layout.topMargin: Theme.unit
            }
            CheckBox {
                id: autoResume
                objectName: "autoResumeBox"
                text: "Resume a CAPTCHA-paused run when its cooldown ends (at most 3 times in a row)"
                Layout.fillWidth: true
            }
            RowLayout {
                spacing: Theme.unit + 2
                Layout.fillWidth: true
                Label {
                    text: "Sync new scrobbles every"
                    color: Theme.text
                    wrapMode: Text.Wrap
                    Layout.minimumWidth: dialog.labelWidth
                    Layout.maximumWidth: dialog.labelWidth
                }
                RowLayout {
                    Layout.minimumWidth: dialog.inputsWidth
                    Layout.maximumWidth: dialog.inputsWidth
                    NumberField {
                        id: syncHours
                        key: "sync_hours"
                        invalid: dialog.verdict.invalid
                    }
                }
                Label {
                    text: "h"
                    color: Theme.dim
                    Layout.minimumWidth: dialog.unitWidth
                    Layout.maximumWidth: dialog.unitWidth
                }
                Label {
                    objectName: "hint_sync_hours"
                    text: "0 = off. While the app runs (also in the tray): an incremental run for the profile "
                          + "collected longest ago, once its last finished run is this old."
                    color: Theme.dim
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }
            }

            Label {
                objectName: "scrapingWarning"
                visible: dialog.verdict.warning
                text: "Faster than the default raises the chance of a CAPTCHA or a block; each CAPTCHA costs a cooldown."
                color: Theme.warn
                wrapMode: Text.Wrap
                Layout.fillWidth: true
                Layout.topMargin: Theme.unit
            }
            Label {
                objectName: "scrapingErrors"
                visible: !dialog.verdict.valid
                text: dialog.verdict.errors.join("\n")
                color: Theme.err
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }
        }
    }

    footer: DialogButtonBox {
        FormButton {
            objectName: "scrapingReset"
            text: "Reset to defaults"
            DialogButtonBox.buttonRole: DialogButtonBox.ResetRole
        }
        FormButton {
            objectName: "scrapingCancel"
            text: "Cancel"
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
        }
        FormButton {
            objectName: "scrapingSave"
            text: "Save"
            look: "filled"
            enabled: dialog.verdict.valid
            DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
        }
    }

    Dialog {
        id: endConfirm
        objectName: "endCooldownConfirm"
        title: "End the cooldown now?"
        parent: Overlay.overlay
        anchors.centerIn: parent
        modal: true
        Overlay.modal: Rectangle { color: Theme.scrim }
        width: 420
        onAccepted: ScrapingSettings.endCooldown()

        Label {
            anchors.left: parent.left
            anchors.right: parent.right
            text: "This clears the recorded CAPTCHA. Starting soon after a CAPTCHA risks another one. "
                  + "Nothing resumes automatically."
            color: Theme.text
            wrapMode: Text.Wrap
        }

        footer: DialogButtonBox {
            FormButton {
                objectName: "endCooldownOk"
                text: "End cooldown"
                look: "filled"
                tone: Theme.err
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            FormButton {
                objectName: "endCooldownCancel"
                text: "Cancel"
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
    }
}
