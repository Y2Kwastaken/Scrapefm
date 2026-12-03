import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import ".."

// A full-width notice: tone "ok", "warn", "err" or "neutral". With ``action`` set, a small link
// at the end (objectName "bannerAction") emits ``actionClicked``.
Rectangle {
    id: banner
    property string tone: "warn"
    property alias text: label.text
    property string action: ""
    signal actionClicked()
    readonly property color ink: tone === "ok" ? Theme.ok : tone === "err" ? Theme.err
                               : tone === "neutral" ? Theme.text : Theme.warn

    implicitHeight: row.implicitHeight + 2 * Theme.cardPadding
    radius: Theme.bannerRadius
    color: tone === "ok" ? Theme.okTint : tone === "err" ? Theme.errTint
         : tone === "neutral" ? Theme.raised : Theme.warnTint
    border.width: 1
    border.color: tone === "neutral" ? Theme.border : ink

    RowLayout {
        id: row
        anchors.fill: parent
        anchors.margins: Theme.cardPadding
        spacing: Theme.cardPadding

        Label {
            id: label
            Layout.fillWidth: true
            verticalAlignment: Text.AlignVCenter
            wrapMode: Text.Wrap
            color: banner.ink
        }
        AbstractButton {
            id: link
            objectName: "bannerAction"
            visible: banner.action !== ""
            text: banner.action
            hoverEnabled: true
            focusPolicy: Qt.TabFocus
            onClicked: banner.actionClicked()
            contentItem: Label {
                text: link.text
                color: banner.ink
                font.underline: link.hovered || link.visualFocus
                font.bold: true
            }
            HoverHandler { cursorShape: Qt.PointingHandCursor }
        }
    }
}
