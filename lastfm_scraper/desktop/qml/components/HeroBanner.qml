import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Effects
import ".."

// The top artist: their image blurred as the background (over a hue gradient seeded from the name,
// which is all that shows without an image or without shaders), a dark left-to-right gradient,
// the image itself, and white text.
Item {
    id: hero
    property string name: ""            // "" = no plays in the range
    property string image: ""           // file URL; "" = none (yet)
    property int plays: 0
    property real share: 0
    property string track: ""
    property int trackPlays: 0
    property string rangeLabel: ""

    readonly property bool effects: GraphicsInfo.api !== GraphicsInfo.Software
    readonly property real hue: {
        var h = 0
        for (var i = 0; i < name.length; i++)
            h = (h * 31 + name.charCodeAt(i)) % 3600
        return h / 3600
    }
    readonly property int radius: 14

    function number(n) {
        return Number(n).toLocaleString(Qt.locale(), "f", 0)
    }

    implicitHeight: 154

    // ---- background
    Rectangle {
        id: hueFill
        anchors.fill: parent
        radius: hero.radius
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0.0; color: Qt.hsla(hero.hue, 0.55, 0.42, 1) }
            GradientStop { position: 1.0; color: Qt.hsla((hero.hue + 0.12) % 1, 0.6, 0.28, 1) }
        }
    }
    Item {
        id: backdrop
        anchors.fill: parent
        visible: false
        layer.enabled: hero.effects && cover.status === Image.Ready

        Image {
            id: cover
            anchors.fill: parent
            anchors.margins: -64            // the blur fades at the edges: keep them outside the banner
            source: hero.image
            fillMode: Image.PreserveAspectCrop
            asynchronous: true
            sourceSize.width: 300
            sourceSize.height: 300
            visible: false
        }
        MultiEffect {
            anchors.fill: cover
            source: cover
            blurEnabled: true
            blur: 1.0
            blurMax: 64
            saturation: 0.2
            autoPaddingEnabled: false
        }
    }
    Rectangle {
        id: backdropMask
        anchors.fill: parent
        radius: hero.radius
        visible: false
        layer.enabled: hero.effects
        layer.smooth: true
    }
    MultiEffect {
        objectName: "heroBackdrop"
        anchors.fill: parent
        source: backdrop
        visible: hero.effects && hero.image !== "" && cover.status === Image.Ready
        maskEnabled: true
        maskSource: backdropMask
        maskThresholdMin: 0.5
        maskSpreadAtMin: 1.0
    }
    Rectangle {
        anchors.fill: parent
        radius: hero.radius
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0.0; color: Qt.rgba(0, 0, 0, 0.62) }
            GradientStop { position: 0.5; color: Qt.rgba(0, 0, 0, 0.38) }
            GradientStop { position: 1.0; color: Qt.rgba(0, 0, 0, 0.12) }
        }
    }

    // ---- content
    RowLayout {
        anchors.fill: parent
        anchors.margins: 16
        spacing: 18
        visible: hero.name !== ""

        Artwork {
            objectName: "heroArtwork"
            source: hero.image
            name: hero.name
            radius: 12
            shadow: true
            Layout.preferredWidth: 122
            Layout.preferredHeight: 122
        }
        ColumnLayout {
            spacing: 2
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter

            Label {
                text: "Top artist · " + hero.rangeLabel
                font.pixelSize: 11
                font.bold: true
                font.capitalization: Font.AllUppercase
                font.letterSpacing: 1.1
                color: Qt.rgba(1, 1, 1, 0.78)
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Label {
                objectName: "heroName"
                text: hero.name
                font.pixelSize: 30
                font.weight: Font.ExtraBold
                color: "#FFFFFF"
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Label {
                objectName: "heroPlays"
                text: hero.number(hero.plays) + (hero.plays === 1 ? " play" : " plays") + " · "
                      + hero.share.toLocaleString(Qt.locale(), "f", 1) + " % of scrobbles"
                font.pixelSize: 14
                color: "#FFFFFF"
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
            Label {
                objectName: "heroTrack"
                visible: hero.track !== ""
                text: "Most played: " + hero.track + " · " + hero.number(hero.trackPlays)
                      + (hero.trackPlays === 1 ? " play" : " plays")
                font.pixelSize: 13
                color: Qt.rgba(1, 1, 1, 0.9)
                elide: Text.ElideRight
                Layout.fillWidth: true
            }
        }
    }
    Label {
        visible: hero.name === ""
        anchors.centerIn: parent
        text: "No scrobbles in this range"
        font.pixelSize: 15
        color: "#FFFFFF"
    }
}
