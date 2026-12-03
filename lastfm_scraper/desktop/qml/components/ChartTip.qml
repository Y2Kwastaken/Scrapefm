import QtQuick
import QtQuick.Controls
import QtQuick.Effects
import ".."

// A chart tooltip: a raised card with a soft shadow (GPU renderers only) beside a point, flipped
// to the other side near the right edge and kept inside the chart. Children go in a Column.
Item {
    id: tip
    default property alias content: column.data
    property real pointX: 0             // the point it describes, in the parent's coordinates
    property real pointY: 0
    property real gap: 12

    readonly property bool effects: GraphicsInfo.api !== GraphicsInfo.Software
    readonly property Item area: parent

    z: 10
    width: column.implicitWidth + 20
    height: column.implicitHeight + 14
    x: area && pointX + gap + width > area.width ? Math.max(0, pointX - gap - width) : pointX + gap
    y: area ? Math.max(0, Math.min(area.height - height, pointY - height / 2)) : 0

    Rectangle {
        id: shape
        visible: false
        anchors.fill: parent
        radius: 8
        color: Theme.raised
        layer.enabled: tip.effects
    }
    MultiEffect {
        visible: tip.effects && tip.visible
        anchors.fill: shape
        source: shape
        shadowEnabled: true
        shadowColor: "#000000"
        shadowOpacity: Theme.light ? 0.18 : 0.45
        shadowBlur: 0.6
        shadowVerticalOffset: 3
        autoPaddingEnabled: true
    }
    Rectangle {
        anchors.fill: parent
        radius: 8
        color: Theme.raised
        border.width: 1
        border.color: Theme.border
    }
    Column {
        id: column
        anchors.centerIn: parent
        spacing: 2
    }
}
