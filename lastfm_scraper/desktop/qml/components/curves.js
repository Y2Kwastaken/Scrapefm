.pragma library

// Smooth paths for QtQuick.Shapes (PathSvg): Catmull-Rom through the points, as cubic Béziers.
// The curve is the same in both directions, so two layers that share a boundary meet exactly.

// " C ..." segments from (xs[0], ys[0]) through every later point (no leading "M").
function through(xs, ys) {
    var n = xs.length, d = ""
    for (var i = 0; i < n - 1; i++) {
        var a = Math.max(0, i - 1), b = Math.min(n - 1, i + 2)
        var c1x = xs[i] + (xs[i + 1] - xs[a]) / 6, c1y = ys[i] + (ys[i + 1] - ys[a]) / 6
        var c2x = xs[i + 1] - (xs[b] - xs[i]) / 6, c2y = ys[i + 1] - (ys[b] - ys[i]) / 6
        d += " C " + c1x + " " + c1y + " " + c2x + " " + c2y + " " + xs[i + 1] + " " + ys[i + 1]
    }
    return d
}

// A closed band between an upper and a lower curve over the same xs.
function band(xs, upper, lower) {
    var n = xs.length
    if (n === 0)
        return "M 0 0"
    var rx = xs.slice().reverse(), rl = lower.slice().reverse()
    return "M " + xs[0] + " " + upper[0] + through(xs, upper)
            + " L " + rx[0] + " " + rl[0] + through(rx, rl) + " Z"
}
