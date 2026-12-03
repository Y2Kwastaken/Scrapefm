import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// Start a run: profile, mode, steps, page budget; Start / Stop after page / Resume #N.
// The form is locked while anything collects; the three buttons follow the snapshot's
// canStart / canStop / canResume. The budget means "N more pages" (the worker counts it from
// the continued or resumed run's pages).
Card {
    id: card
    implicitHeight: form.implicitHeight + 2 * Theme.cardPadding

    readonly property var stepNames: ["profile", "scrobbles", "loved", "charts", "reports", "tags"]
    readonly property bool locked: Collection.owner !== "none"
    property string chosen: ""          // the profile picked in the combo ("" = the shown run's, else the first)
    readonly property string profile: {
        var list = Collection.profiles
        if (chosen !== "" && list.indexOf(chosen) >= 0)
            return chosen
        if (list.indexOf(Collection.username) >= 0)
            return Collection.username
        return list.length > 0 ? list[0] : ""
    }
    readonly property bool budgetValid: budgetField.text === "" || budgetField.acceptableInput
    readonly property int budget: budgetField.text !== "" && budgetField.acceptableInput
                                  ? parseInt(budgetField.text, 10) : 0

    function selectedSteps() {
        var out = []
        for (var i = 0; i < stepNames.length; i++) {
            var box = stepRepeater.itemAt(i)
            if (box !== null && box.checked)
                out.push(stepNames[i])
        }
        return out
    }

    function startRun() {
        Collection.start(profile, fullRadio.checked ? "full" : "incremental", budget, selectedSteps(),
                         continueBox.checked)
    }

    ColumnLayout {
        id: form
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        spacing: Theme.unit + 2

        // Row 1: profile, account, manual login.
        RowLayout {
            spacing: Theme.unit + 2
            Layout.fillWidth: true

            Label {
                text: "Profile"
                color: Theme.dim
            }
            ComboBox {
                id: profileBox
                objectName: "profileBox"
                model: Collection.profiles
                currentIndex: Collection.profiles.indexOf(card.profile)
                displayText: currentIndex < 0 ? "Choose a profile" : currentText
                implicitHeight: Theme.buttonHeight
                enabled: !card.locked
                opacity: enabled ? 1 : Theme.disabledOpacity
                Layout.preferredWidth: 190
                onActivated: index => card.chosen = textAt(index)
            }
            FormButton {
                objectName: "addProfileButton"
                text: "+ Add…"
                enabled: !card.locked
                onClicked: addDialog.open()
            }
            Item { Layout.fillWidth: true }
            Label {
                text: "Account:"
                color: Theme.dim
            }
            Label {
                objectName: "accountLabel"
                text: Collection.accountConfigured ? "configured" : "not configured"
                font.bold: true
                color: Collection.accountConfigured ? Theme.ok : Theme.warn
            }
            Label {
                objectName: "accountHint"
                visible: !Collection.accountConfigured
                text: "full runs need it: set it in .env, or log in by hand"
                color: Theme.dim
                font.pixelSize: 12
                elide: Text.ElideRight
                Layout.maximumWidth: 300
            }
            FormButton {
                objectName: "manualLoginButton"
                text: "Manual login…"
                enabled: Collection.ready && !card.locked
                onClicked: Collection.manualLogin()
            }
        }

        // Row 2: mode and steps.
        RowLayout {
            spacing: Theme.unit
            Layout.fillWidth: true

            Label {
                text: "Mode"
                color: Theme.dim
            }
            RadioButton {
                id: incrementalRadio
                objectName: "mode_incremental"
                text: "Incremental"
                checked: true
                enabled: !card.locked
                opacity: enabled ? 1 : Theme.disabledOpacity
            }
            RadioButton {
                id: fullRadio
                objectName: "mode_full"
                text: "Full"
                enabled: !card.locked
                opacity: enabled ? 1 : Theme.disabledOpacity
            }
            Item { implicitWidth: 2 * Theme.unit }
            Label {
                text: "Steps"
                color: Theme.dim
            }
            Repeater {
                id: stepRepeater
                model: card.stepNames
                CheckBox {
                    required property string modelData
                    objectName: "step_" + modelData
                    text: modelData
                    enabled: !card.locked
                    opacity: enabled ? 1 : Theme.disabledOpacity
                }
            }
            Label {
                text: "(none: default steps)"
                color: Theme.dim
                font.pixelSize: 12
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
        }

        // Row 3: budget, continue, actions.
        RowLayout {
            spacing: Theme.unit + 2
            Layout.fillWidth: true

            Label {
                text: "Page budget"
                color: Theme.dim
            }
            TextField {
                id: budgetField
                objectName: "budgetField"
                placeholderText: "none"
                validator: RegularExpressionValidator { regularExpression: /[1-9][0-9]{0,5}/ }
                inputMethodHints: Qt.ImhDigitsOnly
                implicitHeight: Theme.buttonHeight
                enabled: !card.locked
                opacity: enabled ? 1 : Theme.disabledOpacity
                Layout.preferredWidth: 84
                ToolTip.visible: hovered
                ToolTip.delay: 600
                ToolTip.text: "Pause (resumable) after this many more pages"
            }
            Label {
                text: "more pages"
                color: Theme.dim
                font.pixelSize: 12
            }
            CheckBox {
                id: continueBox
                objectName: "continueBox"
                text: "Continue unfinished run"
                checked: true
                enabled: !card.locked
                opacity: enabled ? 1 : Theme.disabledOpacity
            }
            Item { Layout.fillWidth: true }
            FormButton {
                objectName: "startButton"
                text: "Start"
                look: "filled"
                tone: Theme.button
                enabled: Collection.canStart && card.profile !== "" && card.budgetValid
                onClicked: card.startRun()
            }
            FormButton {
                objectName: "stopButton"
                text: "Stop after page"
                look: "outline"
                tone: Theme.err
                enabled: Collection.canStop
                onClicked: Collection.stop()
            }
            FormButton {
                objectName: "resumeButton"
                text: Collection.resumableRunId > 0 ? "Resume #" + Collection.resumableRunId : "Resume"
                look: "filled"
                tone: Theme.button
                enabled: Collection.canResume && Collection.resumableRunId > 0 && card.budgetValid
                onClicked: Collection.resume(Collection.resumableRunId, card.budget)
            }
        }
    }

    Dialog {
        id: addDialog
        objectName: "addProfileDialog"
        title: "Add a profile"
        parent: Overlay.overlay
        anchors.centerIn: parent
        modal: true
        Overlay.modal: Rectangle { color: Theme.scrim }
        width: 360

        readonly property string name: nameField.text.trim()
        readonly property bool valid: Collection.isValidUsername(name)

        onAboutToShow: {
            nameField.text = ""
            nameField.forceActiveFocus()
        }
        onAccepted: {
            var added = Collection.addProfile(name)
            if (added !== "")
                card.chosen = added
        }

        ColumnLayout {
            anchors.left: parent.left
            anchors.right: parent.right
            spacing: Theme.unit

            TextField {
                id: nameField
                objectName: "profileNameField"
                placeholderText: "Last.fm username"
                Layout.fillWidth: true
                onAccepted: if (addDialog.valid) addDialog.accept()
            }
            Label {
                objectName: "profileNameHint"
                text: addDialog.name === "" || addDialog.valid
                      ? "Added to this list only; stored once a run starts."
                      : "1–64 letters, digits, _ or -."
                color: addDialog.name === "" || addDialog.valid ? Theme.dim : Theme.warn
                font.pixelSize: 12
                wrapMode: Text.Wrap
                Layout.fillWidth: true
            }
        }

        footer: DialogButtonBox {
            FormButton {
                objectName: "addProfileOk"
                text: "Add"
                look: "filled"
                enabled: addDialog.valid
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            FormButton {
                text: "Cancel"
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
    }
}
