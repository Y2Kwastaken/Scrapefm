pragma Singleton
import QtQuick
import QtCore

// Colours, spacing and fonts. The chosen theme is kept in QSettings
// (~/.config/lastfm-scrape/lastfm-scrape.conf, [appearance] theme), never in .env.
QtObject {
    id: theme

    readonly property var names: ["Graphite", "Midnight", "OLED Black", "Rosewood", "Violet", "Light"]
    readonly property var palettes: ({
        "Graphite":   { bg: "#222226", card: "#2E2E32", raised: "#3A3A3F", border: "#3A3A3F", text: "#FFFFFF",
                        dim: "#A0A0A6", accent: "#5A9AEC", accentText: "#78AEED", button: "#1C71D8", light: false },
        "Midnight":   { bg: "#0F1420", card: "#161D2D", raised: "#202A40", border: "#243049", text: "#E8ECF5",
                        dim: "#8F9BB3", accent: "#6B8CF2", accentText: "#9DB4F7", button: "#3B5BDB", light: false },
        "OLED Black": { bg: "#000000", card: "#0E0E10", raised: "#1C1C20", border: "#26262A", text: "#F2F2F2",
                        dim: "#9A9AA0", accent: "#16A9C2", accentText: "#5FD0E2", button: "#0E7C8F", light: false },
        "Rosewood":   { bg: "#1C1716", card: "#26201F", raised: "#352C2A", border: "#3A302E", text: "#F3ECEA",
                        dim: "#ABA09D", accent: "#E0709F", accentText: "#EFA3C3", button: "#B83B72", light: false },
        "Violet":     { bg: "#17141F", card: "#201B2B", raised: "#2D2640", border: "#322A42", text: "#EEE9F7",
                        dim: "#A39BB5", accent: "#9F7FEE", accentText: "#C4B1F6", button: "#6C47D6", light: false },
        "Light":      { bg: "#FAFAFB", card: "#FFFFFF", raised: "#F0F0F2", border: "#E0E0E2", text: "#323233",
                        dim: "#6F6F75", accent: "#1C71D8", accentText: "#1A5FB4", button: "#1C71D8", light: true }
    })

    property Settings store: Settings {
        category: "appearance"
        property string theme: "Graphite"
    }

    // What the user picked: a palette name, or "System" (Light while the desktop is light, else Graphite).
    readonly property string choice: store.theme === "System" || palettes[store.theme] !== undefined
                                     ? store.theme : "Graphite"
    readonly property bool systemLight: Qt.styleHints.colorScheme === Qt.ColorScheme.Light
    readonly property string name: choice === "System" ? (systemLight ? "Light" : "Graphite") : choice
    readonly property var current: palettes[name]
    function setTheme(themeName) {
        if (themeName === "System" || palettes[themeName] !== undefined)
            store.theme = themeName
    }

    readonly property bool light: current.light
    readonly property color bg: current.bg
    readonly property color card: current.card
    readonly property color raised: current.raised
    readonly property color border: current.border
    readonly property color text: current.text
    readonly property color dim: current.dim
    readonly property color accent: current.accent
    readonly property color accentText: current.accentText
    readonly property color button: current.button
    readonly property color buttonText: "#FFFFFF"

    // Status text and tinted backgrounds (banners, pills).
    readonly property color ok: light ? "#17744A" : "#8FF0A4"
    readonly property color okTint: light ? "#E4F4EC" : "#1F3A2C"
    readonly property color warn: light ? "#7A5600" : "#F8E45C"
    readonly property color warnTint: light ? "#FDF3D8" : "#4A3F1F"
    readonly property color err: light ? "#C01C28" : "#FF7B63"
    readonly property color errTint: light ? "#FBE7E8" : "#4A2424"
    readonly property color scrim: Qt.rgba(0, 0, 0, light ? 0.32 : 0.55)     // behind modal dialogs
    readonly property color accentTint: Qt.rgba(accent.r, accent.g, accent.b, light ? 0.12 : 0.22)

    // Chart colours (Insights). Validated with the dataviz palette validator against every theme's
    // card colour: the dark themes pass as designed; Light gets a deeper gold (#D28E05 was 2.76:1 on
    // white) and its own ramp (the dark one's lightest step was 1.46:1 on white), same hues.
    // Categorical, in this order, never cycled: the streamgraph's top five artists.
    readonly property var series: light ? ["#338CED", "#E76624", "#00A888", "#C08405", "#E24D8B"]
                                        : ["#338CED", "#E76624", "#00A888", "#D28E05", "#E24D8B"]
    readonly property color discoveryNew: "#E76624"     // = series[1]
    readonly property color discoveryAll: "#808088"     // neutral, >= 3.4:1 on every card
    // Calendar ramp, step 1 (fewest plays) to 5 (most), and the text on each step.
    readonly property var heatRamp: light ? ["#8DB9F3", "#5A95E6", "#3F79C2", "#35659E", "#264A75"]
                                          : ["#35659E", "#3F79C2", "#5A95E6", "#86B6F2", "#BCD8FA"]
    readonly property var heatRampText: light ? ["#1B2A3D", "#1B2A3D", "#FFFFFF", "#FFFFFF", "#FFFFFF"]
                                              : ["#FFFFFF", "#FFFFFF", "#FFFFFF", "#1B2A3D", "#1B2A3D"]
    // The recap banner's glow: the accent, darkened on dark themes, a pale tint on Light.
    readonly property color recapGlow: light ? Qt.tint(card, Qt.rgba(accent.r, accent.g, accent.b, 0.22))
                                             : Qt.darker(accent, 2.3)

    // State dots (toolbar, later the tray icon).
    readonly property color dotRunning: "#26A269"
    readonly property color dotPaused: "#E5A50A"
    readonly property color dotCooldown: "#E66100"
    readonly property color dotError: "#E01B24"
    readonly property color dotIdle: "#77767B"
    function dotColor(state) {
        switch (state) {
        case "collecting":
        case "stopping": return dotRunning
        case "paused": return dotPaused
        case "cooldown": return dotCooldown
        case "error": return dotError
        default: return dotIdle
        }
    }

    // 6 px grid.
    readonly property int unit: 6
    readonly property int windowMargin: 18
    readonly property int cardPadding: 12
    readonly property int cardRadius: 12
    readonly property int buttonHeight: 34
    readonly property int buttonRadius: 6
    readonly property int bannerRadius: 10
    readonly property int rowHeight: 36
    readonly property int eventRowHeight: 30
    readonly property real disabledOpacity: 0.45
    readonly property int toolbarHeight: 46

    readonly property string monoFamily: "monospace"

    // "H:MM:SS" for a duration in milliseconds (cooldown countdowns).
    function countdown(ms) {
        var s = Math.max(0, Math.round(ms / 1000))
        var h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60)
        s = s % 60
        return h + ":" + (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s
    }
}
