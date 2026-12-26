import QtQuick

Item {
    id: effect
    property real progress: 0
    visible: false
    opacity: 1
    z: 100

    Rectangle {
        anchors.fill: parent
        color: "#32101720"
    }

    Canvas {
        id: canvas
        anchors.fill: parent
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        Connections {
            target: effect
            function onProgressChanged() { canvas.requestPaint() }
        }
        onPaint: {
            var ctx = getContext("2d")
            ctx.clearRect(0, 0, width, height)
            var cx = width * 0.51
            var cy = height * 0.48
            var s = Math.min(width, height)
            var paths = [
                [[0,0],[.16,-.13],[.27,-.32],[.43,-.43],[.49,-.66]],
                [[0,0],[.13,.08],[.31,.09],[.45,.23],[.56,.19]],
                [[0,0],[-.11,-.15],[-.29,-.19],[-.39,-.38],[-.54,-.43]],
                [[0,0],[-.14,.09],[-.23,.29],[-.42,.38],[-.48,.62]],
                [[0,0],[.02,.19],[.11,.38],[.04,.62]],
                [[0,0],[-.04,-.21],[.03,-.39],[-.07,-.63]],
                [[.27,-.32],[.39,-.24],[.53,-.28]],
                [[.31,.09],[.37,.36],[.52,.47]],
                [[-.29,-.19],[-.43,-.08],[-.55,-.13]],
                [[-.23,.29],[-.39,.22],[-.57,.35]],
                [[.11,.38],[.29,.52],[.34,.67]],
                [[-.04,-.21],[-.22,-.35],[-.31,-.57]]
            ]
            ctx.lineCap = "round"
            for (var p = 0; p < paths.length; ++p) {
                var reveal = Math.max(0, Math.min(1, effect.progress * 1.35 - p * 0.025))
                if (reveal <= 0) continue
                var path = paths[p]
                ctx.beginPath()
                ctx.moveTo(cx + path[0][0] * s, cy + path[0][1] * s)
                for (var i = 1; i < path.length; ++i) {
                    var x0 = path[i-1][0]
                    var y0 = path[i-1][1]
                    var x1 = path[i][0]
                    var y1 = path[i][1]
                    var segment = Math.max(0, Math.min(1, reveal * (path.length - 1) - (i - 1)))
                    if (segment <= 0) break
                    ctx.lineTo(cx + (x0 + (x1-x0)*segment) * s,
                               cy + (y0 + (y1-y0)*segment) * s)
                    if (segment < 1) break
                }
                ctx.strokeStyle = p < 6 ? "rgba(238,246,255,.95)" : "rgba(178,204,235,.73)"
                ctx.lineWidth = p < 6 ? 1.7 : 1.05
                ctx.shadowColor = "rgba(119,164,220,.85)"
                ctx.shadowBlur = 7
                ctx.stroke()
            }
            ctx.shadowBlur = 0
            ctx.beginPath()
            ctx.arc(cx, cy, 2 + effect.progress * 5, 0, Math.PI * 2)
            ctx.fillStyle = "rgba(245,250,255,.9)"
            ctx.fill()
        }
    }
}
