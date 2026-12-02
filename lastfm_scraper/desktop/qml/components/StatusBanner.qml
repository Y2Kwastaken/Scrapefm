import QtQuick
import QtQuick.Controls
import ".."

// A full-width notice: tone "ok", "warn" or "err".
Rectangle {
    id: banner
    property string tone: "warn"
    property alias text: label.text

    implicitHeight: label.implicitHeight + 2 * Theme.cardPadding
    radius: Theme.buttonRadius
    color: tone === "ok" ? Theme.okTint : tone === "err" ? Theme.errTint : Theme.warnTint
    border.width: 1
    border.color: tone === "ok" ? Theme.ok : tone === "err" ? Theme.err : Theme.warn

    Label {
        id: label
        anchors.fill: parent
        anchors.margins: Theme.cardPadding
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.Wrap
        color: banner.tone === "ok" ? Theme.ok : banner.tone === "err" ? Theme.err : Theme.warn
    }
}
