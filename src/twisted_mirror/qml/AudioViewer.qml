import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window
import QtMultimedia

Window {
    id: audioWindow
    objectName: "audioWindow"
    required property var appController
    readonly property var colors: appController ? (appController.settings.appearance_colors || ({})) : ({})
    required property var documentController
    property url sourceUrl: ""
    property string displayName: "Audio"
    property bool muted: appController.settings.audio_muted || false

    width: 760
    height: 560
    minimumWidth: 540
    minimumHeight: 390
    color: audioWindow.colors.background || "#111419"
    title: displayName + " — Twisted Mirror Audio"

    function openFor(url, name) {
        player.stop()
        sourceUrl = ""
        sourceUrl = url
        displayName = name || "Audio"
        var savedVolume = appController.settings.audio_volume
        volumeSlider.value = savedVolume === undefined ? 72 : savedVolume
        muted = appController.settings.audio_muted || false
        show()
        raise()
        requestActivate()
    }

    function clock(milliseconds) {
        var seconds = Math.max(0, Math.floor(milliseconds / 1000))
        return Math.floor(seconds / 60).toString().padStart(2, "0") + ":" + (seconds % 60).toString().padStart(2, "0")
    }

    onClosing: function(close) {
        player.stop()
        sourceUrl = ""
        appController.saveAudioState(Math.round(volumeSlider.value), muted)
    }

    MediaPlayer {
        id: player
        objectName: "audioPlayer"
        source: audioWindow.sourceUrl
        audioOutput: AudioOutput {
            id: output
            volume: volumeSlider.value / 100
            muted: audioWindow.muted
        }
    }

    Rectangle {
        anchors.fill: parent
        color: audioWindow.colors.background || "#111419"
        ColumnLayout {
            anchors.fill: parent
            spacing: 0
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 48
                color: audioWindow.colors.panel || "#202631"
                border.color: audioWindow.colors.line || "#394354"
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 9
                    spacing: 8
                    Label { text: "♫"; color: audioWindow.colors.accent || "#8da7ff"; font.pixelSize: 22 }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0
                        Label { Layout.fillWidth: true; text: audioWindow.displayName; color: audioWindow.colors.text || "#e8edf5"; font.weight: Font.DemiBold; elide: Text.ElideMiddle }
                        Label { text: "Local verified session copy"; color: audioWindow.colors.muted || "#9da8b8"; font.pixelSize: 10 }
                    }
                    ToolButton {
                        text: "↗"
                        onClicked: appController.openExternalCopy(audioWindow.sourceUrl)
                        ToolTip.visible: hovered
                        ToolTip.text: "Open in default player"
                    }
                    ToolButton { text: "×"; onClicked: audioWindow.close(); ToolTip.visible: hovered; ToolTip.text: "Close" }
                }
            }

            Item {
                Layout.fillWidth: true
                Layout.fillHeight: true
                ColumnLayout {
                    width: Math.min(parent.width - 60, 620)
                    anchors.centerIn: parent
                    spacing: 14
                    Rectangle {
                        Layout.alignment: Qt.AlignHCenter
                        Layout.preferredWidth: 176
                        Layout.preferredHeight: 176
                        radius: 88
                        color: "#242d3a"
                        border.color: "#596579"
                        border.width: 2
                        Rectangle { anchors.centerIn: parent; width: 118; height: 118; radius: 59; color: "#171d27"; border.color: "#3e4960" }
                        Rectangle { anchors.centerIn: parent; width: 34; height: 34; radius: 17; color: audioWindow.colors.accent || "#8da7ff" }
                        Label { anchors.centerIn: parent; text: "♫"; color: audioWindow.colors.background || "#111419"; font.pixelSize: 17; font.weight: Font.Bold }
                    }
                    Label { Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; text: audioWindow.displayName; elide: Text.ElideMiddle; color: audioWindow.colors.text || "#e8edf5"; font.pixelSize: 19; font.weight: Font.DemiBold }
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
                        Label { text: audioWindow.clock(player.position); color: audioWindow.colors.muted || "#9da8b8"; font.pixelSize: 10 }
                        Item { Layout.fillWidth: true }
                        Label { text: audioWindow.clock(player.duration); color: audioWindow.colors.muted || "#9da8b8"; font.pixelSize: 10 }
                    }
                    RowLayout {
                        Layout.alignment: Qt.AlignHCenter
                        spacing: 8
                        ToolButton {
                            text: "■"
                            enabled: player.source.toString().length > 0
                            onClicked: player.stop()
                            ToolTip.visible: hovered
                            ToolTip.text: "Stop"
                        }
                        ToolButton {
                            text: player.playbackState === MediaPlayer.PlayingState ? "Ⅱ" : "▶"
                            enabled: player.source.toString().length > 0
                            font.pixelSize: 20
                            onClicked: player.playbackState === MediaPlayer.PlayingState ? player.pause() : player.play()
                            ToolTip.visible: hovered
                            ToolTip.text: player.playbackState === MediaPlayer.PlayingState ? "Pause" : "Play"
                        }
                        ToolButton {
                            text: audioWindow.muted ? "🔇" : "🔊"
                            onClicked: audioWindow.muted = !audioWindow.muted
                            ToolTip.visible: hovered
                            ToolTip.text: audioWindow.muted ? "Turn volume on" : "Mute"
                        }
                        Slider { id: volumeSlider; Layout.preferredWidth: 180; from: 0; to: 100; stepSize: 1; value: 72 }
                        Label { text: Math.round(volumeSlider.value) + "%"; color: audioWindow.colors.muted || "#9da8b8"; font.pixelSize: 10; Layout.preferredWidth: 36 }
                        ToolButton {
                            text: "↗"
                            onClicked: appController.openExternalCopy(audioWindow.sourceUrl)
                            ToolTip.visible: hovered
                            ToolTip.text: "Open in default player"
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 34
                color: "#1b212a"
                border.color: "#303a49"
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 12
                    Label {
                        Layout.fillWidth: true
                        text: player.errorString.length > 0 ? player.errorString : (
                            player.mediaStatus === MediaPlayer.LoadingMedia ? "Loading audio…" :
                            player.mediaStatus === MediaPlayer.InvalidMedia ? "This build cannot decode the audio; try the default player." :
                            "Offline playback · " + (player.seekable ? "seekable" : "not seekable")
                        )
                        color: player.errorString.length > 0 ? "#ff8f8f" : audioWindow.colors.muted || "#9da8b8"
                        elide: Text.ElideRight
                        font.pixelSize: 10
                    }
                }
            }
        }
    }
}
