import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import ".."

// One number on the Overview: a dim label over a bold value.
Card {
    id: tile
    property string label: ""
    property string value: ""
    property string detail: ""          // optional small line under the value

    ColumnLayout {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        spacing: 2

        Label {
            text: tile.label
            font.pixelSize: 12
            color: Theme.dim
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
        Label {
            objectName: "tileValue"
            text: tile.value
            font.pixelSize: 21
            font.bold: true
            color: Theme.text
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
        Label {
            objectName: "tileDetail"
            visible: tile.detail !== ""
            text: tile.detail
            font.pixelSize: 12
            color: Theme.dim
            elide: Text.ElideRight
            Layout.fillWidth: true
        }
    }
}
