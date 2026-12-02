import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import ".."

// A page that arrives in a later phase.
Item {
    id: page
    property string title: ""
    property string detail: ""

    Card {
        anchors.centerIn: parent
        width: Math.min(page.width - 2 * Theme.windowMargin, 480)
        height: column.implicitHeight + 2 * Theme.cardPadding

        ColumnLayout {
            id: column
            anchors.fill: parent
            spacing: Theme.unit

            Label {
                text: page.title
                font.pixelSize: 20
                font.bold: true
                color: Theme.text
                Layout.alignment: Qt.AlignHCenter
            }
            Label {
                text: "Coming in a later phase."
                color: Theme.accentText
                Layout.alignment: Qt.AlignHCenter
            }
            Label {
                text: page.detail
                color: Theme.dim
                wrapMode: Text.Wrap
                horizontalAlignment: Text.AlignHCenter
                Layout.fillWidth: true
            }
        }
    }
}
