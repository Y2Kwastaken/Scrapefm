import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import ".."

// The profile and range filter, shared by the Overview and Insights pages: both edit the
// Overview's selection, so switching tabs keeps it. "Data as of" and the sample size on the right.
RowLayout {
    id: bar
    property string prefix: "overview"      // objectNames: <prefix>Profile, Range, Loading, AsOf
    property bool loading: false

    // The rolling ranges, then each calendar year with plays, newest first ("y2023").
    readonly property var rangeKeys: ["all", "12m", "30d", "7d"].concat(Overview.years.map(y => "y" + y))
    readonly property var rangeNames: ["All stored", "Last 12 months", "Last 30 days", "Last 7 days"]
                                      .concat(Overview.years.map(y => String(y)))
    readonly property string rangeName: Overview.range.charAt(0) === "y" ? Overview.range.slice(1)
                                        : rangeNames[Math.max(0, rangeKeys.indexOf(Overview.range))]

    function number(n) {
        return Number(n).toLocaleString(Qt.locale(), "f", 0)
    }
    function asOfText() {
        var text = Overview.asOf > 0
                ? "Data as of " + new Date(Overview.asOf).toLocaleString(Qt.locale(), "MMM d, HH:mm")
                : "Not collected yet"
        if (Overview.total > 0 && Overview.stored < Overview.total)
            text += " · sample: " + number(Overview.stored) + " of " + number(Overview.total) + " scrobbles"
        return text
    }

    spacing: Theme.unit + 2

    Label {
        text: "Profile"
        color: Theme.dim
    }
    ComboBox {
        objectName: bar.prefix + "Profile"
        model: Overview.profiles
        currentIndex: Overview.profiles.indexOf(Overview.profile)
        implicitHeight: Theme.buttonHeight
        Layout.preferredWidth: 180
        onActivated: index => Overview.setProfile(textAt(index))
    }
    Item { implicitWidth: Theme.unit }
    Label {
        text: "Range"
        color: Theme.dim
    }
    ComboBox {
        objectName: bar.prefix + "Range"
        model: bar.rangeNames
        currentIndex: bar.rangeKeys.indexOf(Overview.range)
        implicitHeight: Theme.buttonHeight
        Layout.preferredWidth: 160
        onActivated: index => Overview.setRange(bar.rangeKeys[index])
    }
    Label {
        objectName: bar.prefix + "Loading"
        visible: bar.loading
        text: "Loading…"
        color: Theme.dim
        font.pixelSize: 13
    }
    Item { Layout.fillWidth: true }
    Label {
        objectName: bar.prefix + "AsOf"
        text: bar.asOfText()
        color: Theme.dim
        font.pixelSize: 13
        elide: Text.ElideLeft
        Layout.maximumWidth: bar.parent ? bar.parent.width * 0.55 : 400     // the page column (bar.width would loop)
    }
}
