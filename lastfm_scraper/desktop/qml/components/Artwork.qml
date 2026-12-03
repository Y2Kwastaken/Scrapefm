import QtQuick
import QtQuick.Controls
import QtQuick.Effects
import ".."

// An artist photo or album cover with rounded corners (a circle with radius = width / 2), or a
// monogram tile (raised bg, border, the first letter in bold dim) while there is no image; with
// ``hueFallback`` a gradient seeded from the name instead (the Insights album wall).
// Rounding and the drop shadow need shaders: the software renderer (tests) shows a square image.
Item {
    id: art
    property string source: ""          // a file URL from the image cache; "" = monogram
    property string name: ""
    property real radius: 8
    property bool shadow: false
    property bool hueFallback: false

    readonly property bool effects: GraphicsInfo.api !== GraphicsInfo.Software
    readonly property bool loaded: source !== "" && image.status === Image.Ready
    readonly property string letter: name.length > 0 ? String.fromCodePoint(name.codePointAt(0)).toUpperCase() : "?"
    readonly property real hue: {
        var h = 0
        for (var i = 0; i < name.length; i++)
            h = (h * 31 + name.charCodeAt(i)) % 3600
        return (h * 0.618034) % 1           // golden-ratio spread: similar names get distinct hues
    }
    Gradient {
        id: hueGradient
        orientation: Gradient.Vertical
        GradientStop { position: 0.0; color: Qt.hsla(art.hue, 0.5, 0.46, 1) }
        GradientStop { position: 1.0; color: Qt.hsla((art.hue + 0.1) % 1, 0.55, 0.3, 1) }
    }

    Rectangle {
        id: shadowShape
        anchors.fill: parent
        radius: art.radius
        color: Theme.card
        visible: false
        layer.enabled: art.shadow && art.effects
    }
    MultiEffect {
        visible: art.shadow && art.effects
        anchors.fill: shadowShape
        source: shadowShape
        shadowEnabled: true
        shadowColor: "#000000"
        shadowOpacity: Theme.light ? 0.22 : 0.5
        shadowBlur: 0.5
        shadowVerticalOffset: 2
        autoPaddingEnabled: true
    }

    Rectangle {
        objectName: "monogram"
        anchors.fill: parent
        visible: !art.loaded
        radius: art.radius
        color: Theme.raised
        gradient: art.hueFallback ? hueGradient : null
        border.width: art.hueFallback ? 0 : 1
        border.color: Theme.border

        Label {
            visible: !art.hueFallback
            anchors.centerIn: parent
            text: art.letter
            font.pixelSize: Math.max(11, Math.round(art.height * 0.4))
            font.bold: true
            color: Theme.dim
        }
    }

    Image {
        id: image
        anchors.fill: parent
        source: art.source
        visible: art.loaded && !art.effects
        fillMode: Image.PreserveAspectCrop
        asynchronous: true
        smooth: true
        mipmap: true
        sourceSize.width: 300
        sourceSize.height: 300
    }
    Rectangle {
        id: mask
        anchors.fill: parent
        radius: art.radius
        visible: false
        layer.enabled: art.effects
        layer.smooth: true
    }
    MultiEffect {
        anchors.fill: image
        source: image
        visible: art.loaded && art.effects
        maskEnabled: true
        maskSource: mask
        maskThresholdMin: 0.5
        maskSpreadAtMin: 1.0
    }
}
