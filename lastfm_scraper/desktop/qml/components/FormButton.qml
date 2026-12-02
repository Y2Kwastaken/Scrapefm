import QtQuick
import QtQuick.Controls
import ".."

// A form button: "filled" (white on tone), "outline" (tone on transparent) or "plain" (raised).
// Disabled buttons fade to Theme.disabledOpacity.
Button {
    id: control
    property string look: "plain"
    property color tone: Theme.button

    implicitHeight: Theme.buttonHeight
    leftPadding: 2 * Theme.unit + 2
    rightPadding: 2 * Theme.unit + 2
    opacity: enabled ? 1 : Theme.disabledOpacity

    contentItem: Label {
        text: control.text
        font: control.font
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        color: control.look === "filled" ? Theme.buttonText : control.look === "outline" ? control.tone : Theme.text
    }
    background: Rectangle {
        radius: Theme.buttonRadius
        color: control.look === "filled"
               ? (control.down ? Qt.darker(control.tone, 1.2) : control.hovered ? Qt.lighter(control.tone, 1.12)
                                                                                : control.tone)
               : control.down || control.hovered ? Theme.raised
               : control.look === "plain" ? Qt.lighter(Theme.raised, Theme.light ? 1.0 : 1.08) : "transparent"
        border.width: control.look === "filled" ? 0 : 1
        border.color: control.look === "outline" ? control.tone : Theme.border
    }
}
