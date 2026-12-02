import QtQuick
import QtQuick.Controls
import ".."

// A full-width notice: tone "ok", "warn", "err" or "neutral".
Rectangle {
    id: banner
    property string tone: "warn"
    property alias text: label.text
    readonly property color ink: tone === "ok" ? Theme.ok : tone === "err" ? Theme.err
                               : tone === "neutral" ? Theme.text : Theme.warn

    implicitHeight: label.implicitHeight + 2 * Theme.cardPadding
    radius: Theme.bannerRadius
    color: tone === "ok" ? Theme.okTint : tone === "err" ? Theme.errTint
         : tone === "neutral" ? Theme.raised : Theme.warnTint
    border.width: 1
    border.color: tone === "neutral" ? Theme.border : ink

    Label {
        id: label
        anchors.fill: parent
        anchors.margins: Theme.cardPadding
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.Wrap
        color: banner.ink
    }
}
