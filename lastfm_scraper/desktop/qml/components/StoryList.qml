import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import ".."

// One Insights story: rows of a name, a dim line under it and a value on the right (all text comes
// ready from stories.py).
ColumnLayout {
    id: list
    property var rows: []
    property string prefix: "story"         // objectNames: <prefix>Row<i>, <prefix>Value<i>
    spacing: 8

    Repeater {
        model: list.rows
        RowLayout {
            id: row
            required property int index
            required property var modelData
            objectName: list.prefix + "Row" + index
            spacing: 10
            Layout.fillWidth: true

            ColumnLayout {
                spacing: 0
                Layout.fillWidth: true
                Label {
                    text: row.modelData.primary
                    color: Theme.text
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
                Label {
                    text: row.modelData.secondary
                    font.pixelSize: 12
                    color: Theme.dim
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
            }
            Label {
                objectName: list.prefix + "Value" + row.index
                text: row.modelData.value
                font.pixelSize: 13
                font.bold: true
                color: Theme.text
            }
        }
    }
}
