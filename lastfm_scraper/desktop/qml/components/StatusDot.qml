import QtQuick
import ".."

// The collection state as a coloured dot (error, cooldown, collecting, paused, idle).
Rectangle {
    property string collectionState: "idle"
    implicitWidth: 10
    implicitHeight: 10
    radius: width / 2
    color: Theme.dotColor(collectionState)
}
