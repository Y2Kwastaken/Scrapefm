import QtQuick
import QtQuick.Controls
import ".."

// One segment of the toolbar's view switcher: white on the theme's button colour when checked.
Button {
    id: control
    checkable: true
    implicitHeight: Theme.buttonHeight
    leftPadding: 2 * Theme.cardPadding
    rightPadding: 2 * Theme.cardPadding

    contentItem: Label {
        text: control.text
        font: control.font
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        color: control.checked ? Theme.buttonText : Theme.text
    }
    background: Rectangle {
        radius: Theme.buttonRadius
        color: control.checked ? Theme.button : control.hovered ? Theme.raised : "transparent"
    }
}
