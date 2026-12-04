import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// "Hidden artists…": artists left out of the Overview and Insights (junk scrobbles, podcasts, ...).
// Kept in the app's settings; the stored plays and the API are untouched, so showing one again
// brings everything back. Names match ignoring case.
Dialog {
    id: dialog
    objectName: "hiddenDialog"
    title: "Hidden artists"
    parent: Overlay.overlay
    anchors.centerIn: parent
    modal: true
    standardButtons: Dialog.Close
    Overlay.modal: Rectangle { color: Theme.scrim }
    width: Math.min(480, parent ? parent.width - 2 * Theme.windowMargin : 480)

    function add() {
        if (Overview.hideArtist(nameField.text))
            nameField.text = ""
    }

    onOpened: nameField.forceActiveFocus()

    ColumnLayout {
        anchors.left: parent.left
        anchors.right: parent.right
        spacing: Theme.unit + 4

        Label {
            text: "Hidden artists are left out of every count, chart and story on the Overview and "
                  + "Insights. Your stored plays don't change."
            color: Theme.dim
            wrapMode: Text.Wrap
            Layout.fillWidth: true
        }
        RowLayout {
            spacing: Theme.unit
            Layout.fillWidth: true
            TextField {
                id: nameField
                objectName: "hiddenNameField"
                placeholderText: "Artist name, e.g. None"
                implicitHeight: Theme.buttonHeight
                Layout.fillWidth: true
                onAccepted: dialog.add()
            }
            FormButton {
                objectName: "hiddenAddButton"
                text: "Hide"
                look: "filled"
                enabled: nameField.text.trim().length > 0
                onClicked: dialog.add()
            }
        }
        Label {
            objectName: "hiddenEmpty"
            visible: Overview.hiddenArtists.length === 0
            text: "Nothing hidden."
            color: Theme.dim
        }
        Repeater {
            model: Overview.hiddenArtists
            RowLayout {
                id: row
                required property int index
                required property string modelData
                objectName: "hiddenRow" + index
                spacing: Theme.unit
                Layout.fillWidth: true
                Label {
                    text: row.modelData
                    color: Theme.text
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
                FormButton {
                    objectName: "hiddenShow" + row.index
                    text: "Show again"
                    onClicked: Overview.unhideArtist(row.modelData)
                }
            }
        }
    }
}
