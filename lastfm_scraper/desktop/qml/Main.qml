import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import LastfmScrape
import "components"

ApplicationWindow {
    id: window
    objectName: "mainWindow"

    width: 1040
    height: 720
    minimumWidth: 820
    minimumHeight: 560
    visible: true        // the app sets it (hidden with --hidden); closing goes to the tray (app.py)
    title: "Last.fm Scrape"
    color: Theme.bg

    // Fusion draws its controls (menus, scroll bars, buttons) from this palette.
    palette.window: Theme.bg
    palette.windowText: Theme.text
    palette.base: Theme.card
    palette.alternateBase: Theme.raised
    palette.text: Theme.text
    palette.button: Theme.raised
    palette.buttonText: Theme.text
    palette.brightText: Theme.buttonText
    palette.highlight: Theme.button
    palette.highlightedText: Theme.buttonText
    palette.accent: Theme.accent
    palette.link: Theme.accentText
    palette.linkVisited: Theme.accentText
    palette.placeholderText: Theme.dim
    palette.toolTipBase: Theme.raised
    palette.toolTipText: Theme.text
    palette.light: Qt.lighter(Theme.raised, 1.3)
    palette.midlight: Theme.raised
    palette.mid: Theme.border
    palette.dark: Qt.darker(Theme.card, 1.3)
    palette.shadow: Qt.darker(Theme.bg, 2.0)

    signal quitRequested()      // the menu's Quit: the app stops this app's run after its page, then exits
    signal closeRequested()     // the window's close button: the app hides to the tray (or quits without one)

    // Handled here, not by a Python event filter on the window: that would run Python for every
    // event the window gets (each wheel notch, mouse move, frame), waiting on the GIL whenever a
    // background thread computes.
    onClosing: close => {
        close.accepted = false
        window.closeRequested()
    }

    readonly property var pages: ["Collection", "Overview", "Insights"]
    property int currentPage: 0

    // Wall-clock time for the cooldown countdown; ticks only while a cooldown is shown.
    property double now: Date.now()
    Timer {
        interval: 1000
        repeat: true
        running: Collection.cooldownUntil > 0
        triggeredOnStart: true
        onTriggered: window.now = Date.now()
    }

    function stateText() {
        if (!Collection.ready)
            return "Starting…"
        var run = Collection.runId
        var resumable = Collection.runStatus === "paused" || Collection.runStatus === "stopped"
                ? run : Collection.resumableRunId
        switch (Collection.state) {
        case "collecting":
            return Collection.owner === "other" ? "Collecting in PID " + Collection.otherPid + " · run #" + run
                                                : "Collecting · run #" + run
        case "stopping":
            return "Stopping… · run #" + run
        case "cooldown":
            return "Cooldown " + Theme.countdown(Collection.cooldownUntil - now)
        case "paused":
            return resumable > 0 ? "Paused · run #" + resumable + " resumable" : "Paused"
        case "error":
            return "Error · run #" + run + " failed"
        default:
            return "Idle"
        }
    }

    header: ToolBar {
        implicitHeight: Theme.toolbarHeight
        background: Rectangle {
            color: Theme.card
            Rectangle {
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Theme.border
            }
        }

        Item {
            anchors.fill: parent
            anchors.leftMargin: Theme.windowMargin
            anchors.rightMargin: Theme.unit

            RowLayout {
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                width: Math.max(0, switcher.x - Theme.cardPadding)
                spacing: Theme.unit + 2

                StatusDot {
                    objectName: "stateDot"
                    collectionState: Collection.state
                }
                Label {
                    objectName: "stateLabel"
                    text: window.stateText()
                    color: Theme.text
                    elide: Text.ElideRight
                    Layout.fillWidth: true
                }
            }

            Row {
                id: switcher
                anchors.centerIn: parent
                spacing: 2

                ButtonGroup { id: pageGroup }
                Repeater {
                    model: window.pages
                    SegmentButton {
                        required property string modelData
                        required property int index
                        objectName: "page_" + modelData
                        text: modelData
                        ButtonGroup.group: pageGroup
                        checked: window.currentPage === index
                        onClicked: window.currentPage = index
                    }
                }
            }

            ToolButton {
                id: menuButton
                objectName: "menuButton"
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: "☰"
                font.pixelSize: 18
                onClicked: mainMenu.popup(menuButton, menuButton.width - mainMenu.width, menuButton.height)

                Menu {
                    id: mainMenu
                    objectName: "mainMenu"
                    onAboutToShow: Autostart.refresh()     // the entry may have been removed elsewhere

                    MenuItem {
                        objectName: "searchItem"
                        text: "Search…"
                        onTriggered: searchDialog.open()
                    }
                    MenuItem {
                        objectName: "compareItem"
                        text: "Compare years…"
                        enabled: Overview.years.length >= 2
                        onTriggered: compareDialog.open()
                    }
                    MenuSeparator {}
                    Menu {
                        title: "Theme"
                        // One item per Theme.names entry; written out so each has an objectName.
                        ButtonGroup { id: themeGroup }
                        MenuItem { objectName: "theme_Graphite"; text: "Graphite"; checkable: true; ButtonGroup.group: themeGroup; checked: Theme.choice === text; onTriggered: Theme.setTheme(text) }
                        MenuItem { objectName: "theme_Midnight"; text: "Midnight"; checkable: true; ButtonGroup.group: themeGroup; checked: Theme.choice === text; onTriggered: Theme.setTheme(text) }
                        MenuItem { objectName: "theme_OLED Black"; text: "OLED Black"; checkable: true; ButtonGroup.group: themeGroup; checked: Theme.choice === text; onTriggered: Theme.setTheme(text) }
                        MenuItem { objectName: "theme_Rosewood"; text: "Rosewood"; checkable: true; ButtonGroup.group: themeGroup; checked: Theme.choice === text; onTriggered: Theme.setTheme(text) }
                        MenuItem { objectName: "theme_Violet"; text: "Violet"; checkable: true; ButtonGroup.group: themeGroup; checked: Theme.choice === text; onTriggered: Theme.setTheme(text) }
                        MenuItem { objectName: "theme_Light"; text: "Light"; checkable: true; ButtonGroup.group: themeGroup; checked: Theme.choice === text; onTriggered: Theme.setTheme(text) }
                        MenuItem { objectName: "theme_System"; text: "Match system"; checkable: true; ButtonGroup.group: themeGroup; checked: Theme.choice === "System"; onTriggered: Theme.setTheme("System") }
                    }
                    MenuItem {
                        objectName: "scrapingItem"
                        text: "Scraping settings…"
                        onTriggered: scrapingDialog.open()
                    }
                    MenuItem {
                        objectName: "backupItem"
                        text: Collection.backupState === "running" ? "Backing up…" : "Back up database"
                        enabled: Collection.backupState !== "running"
                        onTriggered: { Collection.backup(); backupDialog.open() }
                    }
                    MenuItem {
                        objectName: "hiddenItem"
                        text: "Hidden artists and tracks…"
                        onTriggered: hiddenDialog.open()
                    }
                    MenuSeparator {}
                    MenuItem {
                        objectName: "autostartItem"
                        text: "Start at login"
                        checkable: true
                        checked: Autostart.enabled
                        onTriggered: {
                            Autostart.setEnabled(checked)
                            checked = Qt.binding(function() { return Autostart.enabled })   // re-sync: the click toggled it itself
                        }
                    }
                    MenuItem {
                        text: "About"
                        onTriggered: aboutDialog.open()
                    }
                    MenuSeparator {}
                    MenuItem {
                        objectName: "quitItem"
                        text: "Quit"
                        onTriggered: window.quitRequested()
                    }
                }
            }
        }
    }

    StackLayout {
        objectName: "pages"
        anchors.fill: parent
        currentIndex: window.currentPage

        CollectionPage {
            now: window.now
            onSettingsRequested: scrapingDialog.open()
        }
        OverviewPage {}
        InsightsPage {}
    }

    ScrapingDialog {
        id: scrapingDialog
        now: window.now
    }

    HiddenDialog {
        id: hiddenDialog
    }
    SearchDialog {
        id: searchDialog
    }
    Dialog {
        id: backupDialog
        objectName: "backupDialog"
        title: "Back up database"
        parent: Overlay.overlay
        anchors.centerIn: parent
        modal: true
        Overlay.modal: Rectangle { color: Theme.scrim }
        width: Math.min(560, parent ? parent.width - 2 * Theme.windowMargin : 560)
        footer: DialogButtonBox {
            FormButton {
                objectName: "backupOpenFolder"
                text: "Open folder"
                visible: Collection.backupState === "done"
                onClicked: Qt.openUrlExternally(Collection.backupFolderUrl)
            }
            FormButton {
                text: "Close"
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
        Label {
            objectName: "backupText"
            anchors.left: parent.left
            anchors.right: parent.right
            wrapMode: Text.WrapAnywhere
            color: Collection.backupState === "failed" ? Theme.err : Theme.text
            text: Collection.backupState === "running" ? "Copying the database…"
                  : Collection.backupState === "done" ? "Saved a copy to " + Collection.backupPath
                  : Collection.backupState === "failed" ? "The backup failed: " + Collection.backupError : ""
        }
    }
    CompareDialog {
        id: compareDialog
    }
    ArtistDialog {
        id: artistDialog
    }

    Shortcut {
        sequences: [StandardKey.Find]
        onActivated: searchDialog.open()
    }

    // The one artist/track menu every list shares (a right-click calls Explore.showMenu).
    Menu {
        id: nameMenu
        objectName: "nameMenu"
        property string artist: ""
        property string track: ""
        MenuItem {
            objectName: "nameMenuOpen"
            text: "Open " + nameMenu.artist
            onTriggered: Explore.openArtist(nameMenu.artist)
        }
        MenuSeparator {}
        MenuItem {
            objectName: "nameMenuHideTrack"
            text: "Hide track “" + nameMenu.track + "”"
            visible: nameMenu.track !== ""
            height: visible ? implicitHeight : 0
            onTriggered: Overview.hideTrack(nameMenu.artist, nameMenu.track)
        }
        MenuItem {
            objectName: "nameMenuHideArtist"
            text: "Hide artist " + nameMenu.artist
            onTriggered: Overview.hideArtist(nameMenu.artist)
        }
    }
    Connections {
        target: Explore
        function onMenuRequested(artist, track) {
            nameMenu.artist = artist
            nameMenu.track = track
            nameMenu.popup()
        }
        function onArtistOpened() {
            searchDialog.close()
            artistDialog.open()
        }
    }

    Dialog {
        id: aboutDialog
        title: "About"
        anchors.centerIn: parent
        modal: true
        standardButtons: Dialog.Close
        Overlay.modal: Rectangle { color: Theme.scrim }

        Label {
            text: "Last.fm Scrape " + Qt.application.version
                  + "\nCollects a Last.fm profile's listening history into SQLite."
            color: Theme.text
        }
    }
}
