import QtQuick
import QtQuick.Controls
import ".."

// A line in a ChartTip: dim by default, bold text for the value line.
Label {
    property bool strong: false
    font.pixelSize: strong ? 13 : 12
    font.bold: strong
    color: strong ? Theme.text : Theme.dim
}
