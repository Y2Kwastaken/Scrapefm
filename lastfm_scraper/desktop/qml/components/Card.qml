import QtQuick
import ".."

// A themed card; children go inside the padding.
Rectangle {
    default property alias content: inner.data
    property alias padding: inner.anchors.margins

    color: Theme.card
    radius: Theme.cardRadius
    border.color: Theme.border
    border.width: 1

    Item {
        id: inner
        anchors.fill: parent
        anchors.margins: Theme.cardPadding
    }
}
