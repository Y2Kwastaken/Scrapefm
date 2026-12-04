import QtQuick

// Scrolling for a Flickable (a page, a dialog, a list) that feels like a desktop app.
//
// A mouse wheel (no scroll phase) glides `lineHeight` × the system's wheel lines per notch, easing
// out over `glideMs`; notches that come quickly add up and speed up (up to `maxBoost`×), the way
// browsers do. A touchpad (scroll phases, pixel deltas) moves the page 1:1 with the fingers and
// keeps coasting at the fingers' speed when they lift.
//
// Qt Quick's own handling moves 72 px for a first notch and ~30 px for quick ones after it, and on
// Wayland it may follow the wheel's 15 px pixel delta instead: a long page barely moves.
// Put it inside the Flickable's content (or a ListView) so it sees the wheel before the Flickable.
WheelHandler {
    id: handler
    property Flickable flickable
    property real lineHeight: 40
    property int glideMs: 160
    property real maxBoost: 2.4

    // ---- internal
    property real goal: 0                   // where the glide ends
    property var recent: []                 // [time ms, |notches|] of the last wheel events
    property var samples: []                // [time ms, pixels] of the last touchpad moves
    property NumberAnimation glide: NumberAnimation {
        target: handler.flickable
        property: "contentY"
        duration: handler.glideMs
        easing.type: Easing.OutCubic
    }

    target: null
    acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad

    function top() { return flickable.originY }
    function bottom() { return flickable.originY + Math.max(0, flickable.contentHeight - flickable.height) }
    function clamp(y) { return Math.max(top(), Math.min(bottom(), y)) }

    function boost(notches) {
        var now = Date.now()
        recent = recent.filter(r => now - r[0] < 200).concat([[now, Math.abs(notches)]])
        var burst = recent.reduce((sum, r) => sum + r[1], 0)       // notches in the last 0.2 s
        return Math.min(maxBoost, 1 + Math.max(0, burst - 1.5) * 0.35)
    }

    function wheelNotch(angle) {
        var notches = angle / 120
        var step = notches * Qt.styleHints.wheelScrollLines * lineHeight * boost(notches)
        var from = glide.running ? goal : flickable.contentY
        goal = clamp(from - step)
        flickable.cancelFlick()
        glide.stop()
        if (goal === flickable.contentY)
            return
        glide.from = flickable.contentY
        glide.to = goal
        glide.start()
    }

    function touchpad(dy, phase) {
        var now = Date.now()
        glide.stop()
        if (phase === Qt.ScrollBegin) {
            samples = []
            flickable.cancelFlick()
        }
        if (dy !== 0) {
            flickable.contentY = clamp(flickable.contentY - dy)
            samples = samples.filter(s => now - s[0] < 100).concat([[now, dy]])
        }
        if (phase === Qt.ScrollEnd) {                // the fingers lifted: coast at their speed
            var recentMoves = samples.filter(s => now - s[0] < 100)
            samples = []
            if (recentMoves.length >= 2) {
                var span = Math.max(16, now - recentMoves[0][0])
                var velocity = recentMoves.reduce((sum, s) => sum + s[1], 0) / span * 1000
                if (Math.abs(velocity) > 150)
                    flickable.flick(0, velocity)
            }
        }
    }

    onWheel: event => {
        var f = handler.flickable
        if (!f || f.contentHeight <= f.height || (event.angleDelta.y === 0 && event.pixelDelta.y === 0
                                                   && event.phase !== Qt.ScrollEnd)) {
            event.accepted = false              // sideways, or nothing to scroll: someone else's
            return
        }
        if (event.phase === Qt.NoScrollPhase && event.angleDelta.y !== 0)
            handler.wheelNotch(event.angleDelta.y)
        else
            handler.touchpad(event.pixelDelta.y !== 0 ? event.pixelDelta.y : event.angleDelta.y / 8, event.phase)
        event.accepted = true
    }
}
