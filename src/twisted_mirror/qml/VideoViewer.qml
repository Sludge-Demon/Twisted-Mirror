import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import QtMultimedia

Window {
    id: videoWindow
    required property var appController
    readonly property var colors: appController ? (appController.settings.appearance_colors || ({})) : ({})
    required property var documentController
    property url sourceUrl: ""
    property string displayName: "Video"
    property bool muted: appController.settings.audio_muted || false

    width: 1040
    height: 700
    minimumWidth: 640
    minimumHeight: 450
    color: videoWindow.colors.background || "#080a0e"
    title: displayName + " — Twisted Mirror Video"

    function openFor(url, name) {
        player.stop()
        sourceUrl = ""
        sourceUrl = url
        displayName = name || "Video"
        var savedVolume = appController.settings.audio_volume
        volumeSlider.value = savedVolume === undefined ? 72 : savedVolume
        muted = appController.settings.audio_muted || false
        show()
        raise()
        requestActivate()
    }

    function clock(milliseconds) {
        var total = Math.max(0, Math.floor(milliseconds / 1000))
        var hours = Math.floor(total / 3600)
        var minutes = Math.floor((total % 3600) / 60)
        var seconds = total % 60
        return (hours > 0 ? hours.toString().padStart(2, "0") + ":" : "")
            + minutes.toString().padStart(2, "0") + ":" + seconds.toString().padStart(2, "0")
    }

    onClosing: function(close) {
        player.stop()
        sourceUrl = ""
        appController.saveAudioState(Math.round(volumeSlider.value), muted)
    }

    MediaPlayer {
        id: player
        source: videoWindow.sourceUrl
        videoOutput: videoOutput
        audioOutput: AudioOutput {
            volume: volumeSlider.value / 100
            muted: videoWindow.muted
        }
    }

    Rectangle {
        anchors.fill: parent
        color: videoWindow.colors.background || "#080a0e"
        ColumnLayout {
            anchors.fill: parent
            spacing: 0

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 48
                color: videoWindow.colors.panel || "#202631"
                border.color: videoWindow.colors.line || "#394354"
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 9
                    spacing: 7
                    Label { text: "▶"; color: videoWindow.colors.accent || "#8da7ff"; font.pixelSize: 18 }
                    Label { Layout.fillWidth: true; text: videoWindow.displayName; color: videoWindow.colors.text || "#e8edf5"; font.weight: Font.DemiBold; elide: Text.ElideMiddle }
                    ToolButton { text: "⛶"; onClicked: videoWindow.visibility === Window.FullScreen ? videoWindow.showNormal() : videoWindow.showFullScreen(); ToolTip.visible: hovered; ToolTip.text: "Toggle full screen" }
                    ToolButton { text: "↗"; onClicked: appController.openExternalCopy(videoWindow.sourceUrl); ToolTip.visible: hovered; ToolTip.text: "Open a separate copy in the default video player" }
                    ToolButton { text: "×"; onClicked: videoWindow.close(); ToolTip.visible: hovered; ToolTip.text: "Close" }
                }
            }

            VideoOutput {
                id: videoOutput
                Layout.fillWidth: true
                Layout.fillHeight: true
                fillMode: VideoOutput.PreserveAspectFit
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 94
                color: "#171c24"
                border.color: "#303a49"
                ColumnLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 12
                    anchors.topMargin: 6
                    anchors.bottomMargin: 5
                    spacing: 2
                    Slider {
                        id: seekSlider
                        Layout.fillWidth: true
                        from: 0
                        to: Math.max(1, player.duration)
                        value: player.position
                        enabled: player.seekable
                        onMoved: player.position = value
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Label { text: videoWindow.clock(player.position); color: videoWindow.colors.muted || "#9da8b8"; font.pixelSize: 10 }
                        Label { text: "/ " + videoWindow.clock(player.duration); color: "#697689"; font.pixelSize: 10 }
                        Item { Layout.fillWidth: true }
                        ToolButton { text: "■"; onClicked: player.stop(); ToolTip.visible: hovered; ToolTip.text: "Stop" }
                        ToolButton { text: player.playbackState === MediaPlayer.PlayingState ? "Ⅱ" : "▶"; font.pixelSize: 18; onClicked: player.playbackState === MediaPlayer.PlayingState ? player.pause() : player.play(); ToolTip.visible: hovered; ToolTip.text: player.playbackState === MediaPlayer.PlayingState ? "Pause" : "Play" }
                        ToolButton { text: videoWindow.muted ? "🔇" : "🔊"; onClicked: videoWindow.muted = !videoWindow.muted; ToolTip.visible: hovered; ToolTip.text: videoWindow.muted ? "Turn volume on" : "Mute" }
                        Slider { id: volumeSlider; Layout.preferredWidth: 150; from: 0; to: 100; stepSize: 1; value: 72 }
                        ComboBox {
                            id: speedCombo
                            model: ["0.5×", "0.75×", "1×", "1.25×", "1.5×", "2×"]
                            currentIndex: 2
                            onActivated: player.playbackRate = [0.5, 0.75, 1, 1.25, 1.5, 2][currentIndex]
                            ToolTip.visible: hovered
                            ToolTip.text: "Playback speed"
                        }
                    }
                    Label {
                        Layout.fillWidth: true
                        text: player.errorString.length > 0 ? player.errorString : "Offline playback · MP4 codec support is provided by the bundled Qt media backend"
                        color: player.errorString.length > 0 ? "#ff8f8f" : "#697689"
                        elide: Text.ElideRight
                        font.pixelSize: 9
                    }
                }
            }
        }
    }

    Shortcut { sequence: "Space"; onActivated: player.playbackState === MediaPlayer.PlayingState ? player.pause() : player.play() }
    Shortcut { sequence: "Escape"; onActivated: videoWindow.visibility === Window.FullScreen ? videoWindow.showNormal() : videoWindow.close() }
}
