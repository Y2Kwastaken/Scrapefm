import QtQuick
import QtQuick.Controls
import ".."

// A run status ("completed", "paused", ...) as a small tinted label:
// running ok, paused warn, failed err, anything else (completed, stopped, pending) accent.
Rectangle {
    id: pill
    property string status: ""
    readonly property string tone: status === "running" ? "ok" : status === "paused" ? "warn"
                                 : status === "failed" ? "err" : "accent"

    implicitWidth: label.implicitWidth + 2 * Theme.unit + 4
    implicitHeight: label.implicitHeight + Theme.unit
    radius: height / 2
    color: tone === "ok" ? Theme.okTint : tone === "warn" ? Theme.warnTint : tone === "err" ? Theme.errTint
                                                                                            : Theme.accentTint
    visible: status !== ""

    Label {
        id: label
        anchors.centerIn: parent
        text: pill.status
        font.pixelSize: 12
        color: pill.tone === "ok" ? Theme.ok : pill.tone === "warn" ? Theme.warn : pill.tone === "err" ? Theme.err
                                                                                                    : Theme.accentText
    }
}
