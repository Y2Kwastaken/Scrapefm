.pragma library

// Number and date text shared by the Insights charts (the machine's locale and timezone).

function number(n) {
    return Number(n).toLocaleString(Qt.locale(), "f", 0)
}

function plays(n) {
    return number(n) + (n === 1 ? " play" : " plays")
}

// 1.2k, 3M: axis labels.
function short(v) {
    if (v >= 1000000)
        return (v / 1000000).toLocaleString(Qt.locale(), "f", v % 1000000 ? 1 : 0) + "M"
    if (v >= 1000)
        return (v / 1000).toLocaleString(Qt.locale(), "f", v % 1000 ? 1 : 0) + "k"
    return Number(v).toLocaleString(Qt.locale(), "f", 0)
}

// Tick labels: "6 Nov", "Nov 2026", "2026".
function tick(t, bucket) {
    var d = new Date(t)
    if (bucket === "year")
        return d.toLocaleDateString(Qt.locale(), "yyyy")
    if (bucket === "month")
        return d.toLocaleDateString(Qt.locale(), "MMM yyyy")
    return d.toLocaleDateString(Qt.locale(), "MMM d")
}

// Tooltip titles: "Tue 6 Nov 2026", "Week of 2 Nov 2026", "November 2026".
function bucketTitle(t, bucket) {
    var d = new Date(t)
    if (bucket === "year")
        return d.toLocaleDateString(Qt.locale(), "yyyy")
    if (bucket === "month")
        return d.toLocaleDateString(Qt.locale(), "MMMM yyyy")
    if (bucket === "week")
        return "Week of " + d.toLocaleDateString(Qt.locale(), "MMM d, yyyy")
    return d.toLocaleDateString(Qt.locale(), "ddd d MMM yyyy")
}

function day(t) {
    return new Date(t).toLocaleDateString(Qt.locale(), "ddd d MMM yyyy")
}

// "2 Nov – 1 Dec 2026", "17 May 2018 – 1 Dec 2026"
function span(a, b) {
    var da = new Date(a), db = new Date(b)
    var last = db.toLocaleDateString(Qt.locale(), "MMM d, yyyy")
    if (a === b)
        return last
    var first = da.toLocaleDateString(Qt.locale(), da.getFullYear() === db.getFullYear() ? "MMM d" : "MMM d, yyyy")
    return first + " – " + last
}

function hour(h) {
    h = ((h % 24) + 24) % 24
    return (h < 10 ? "0" : "") + h + ":00"
}

// A "nice" gridline step >= raw: 1, 2, 2.5, 5 x 10^k.
function niceStep(raw) {
    if (raw <= 1)
        return 1
    var mag = Math.pow(10, Math.floor(Math.log(raw) / Math.LN10))
    var steps = mag >= 10 ? [1, 2, 2.5, 5, 10] : [1, 2, 5, 10]
    for (var i = 0; i < steps.length; i++)
        if (steps[i] * mag >= raw)
            return steps[i] * mag
    return 10 * mag
}

// Indexes of up to five evenly spaced ticks over n points.
function ticks(n) {
    var out = []
    for (var k = 0; k < 5 && n > 0; k++) {
        var i = Math.round((n - 1) * k / 4)
        if (out.indexOf(i) < 0)
            out.push(i)
    }
    return out
}
