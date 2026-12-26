import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Pdf
import QtQuick.Window

Window {
    id: pdfWindow
    required property var documentController
    required property var appController
    readonly property var colors: appController ? (appController.settings.appearance_colors || ({})) : ({})
    property url sourceUrl: ""
    property string displayName: "PDF"
    property bool documentPasswordNeeded: false
    property string fitMode: "width"

    width: 1080
    height: 800
    minimumWidth: 650
    minimumHeight: 460
    color: pdfWindow.colors.background || "#111419"
    title: displayName + " — Twisted Mirror PDF"

    function applyFit() {
        if (pdfDocument.status !== PdfDocument.Ready)
            return
        if (fitMode === "width")
            pdfView.scaleToWidth(viewport.width - 28, viewport.height - 20)
        else if (fitMode === "page")
            pdfView.scaleToPage(viewport.width - 28, viewport.height - 20)
        else if (fitMode === "actual")
            pdfView.resetScale()
    }
    function setManualScale(value) {
        fitMode = "custom"
        pdfView.renderScale = Math.max(0.20, Math.min(8, value))
    }
    function openFor(url, name) {
        sourceUrl = ""
        displayName = name || "PDF"
        documentPasswordNeeded = false
        fitMode = "width"
        passwordField.clear()
        searchField.clear()
        pdfView.pageRotation = 0
        pdfView.resetScale()
        sourceUrl = url
        show()
        raise()
        requestActivate()
    }

    onClosing: sourceUrl = ""

    PdfDocument {
        id: pdfDocument
        source: pdfWindow.sourceUrl
        onPasswordRequired: pdfWindow.documentPasswordNeeded = true
        onStatusChanged: {
            if (pdfDocument.status === PdfDocument.Ready) {
                pdfWindow.documentPasswordNeeded = false
                pdfView.goToPage(0)
                Qt.callLater(pdfWindow.applyFit)
            }
        }
    }

    Rectangle {
        anchors.fill: parent
        color: pdfWindow.colors.background || "#111419"
        ColumnLayout {
            anchors.fill: parent
            spacing: 0

            Rectangle {
                z: 20
                Layout.fillWidth: true
                Layout.preferredHeight: 52
                color: pdfWindow.colors.panel || "#202631"
                border.color: pdfWindow.colors.line || "#394354"
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 9
                    spacing: 6
                    Label { text: "▥"; color: pdfWindow.colors.accent || "#8da7ff"; font.pixelSize: 20 }
                    Label { Layout.fillWidth: true; Layout.minimumWidth: 80; text: pdfWindow.displayName; color: pdfWindow.colors.text || "#e8edf5"; font.weight: Font.DemiBold; elide: Text.ElideMiddle }
                    TextField {
                        id: passwordField
                        visible: pdfWindow.documentPasswordNeeded
                        Layout.preferredWidth: 120
                        placeholderText: "PDF password"
                        echoMode: TextInput.Password
                        onAccepted: { pdfDocument.password = text; clear() }
                    }
                    TextField {
                        id: searchField
                        Layout.preferredWidth: Math.min(220, pdfWindow.width * 0.22)
                        placeholderText: "Search PDF"
                        selectByMouse: true
                        onAccepted: pdfView.searchForward()
                    }
                    ToolButton { text: "‹"; enabled: searchField.text.length > 0; onClicked: pdfView.searchBack(); ToolTip.visible: hovered; ToolTip.text: "Previous search result" }
                    ToolButton { text: "›"; enabled: searchField.text.length > 0; onClicked: pdfView.searchForward(); ToolTip.visible: hovered; ToolTip.text: "Next search result" }
                    ToolButton { text: "⇤"; enabled: pdfView.currentPage > 0; onClicked: pdfView.goToPage(pdfView.currentPage - 1); ToolTip.visible: hovered; ToolTip.text: "Previous page" }
                    TextField {
                        id: pageField
                        Layout.preferredWidth: 48
                        horizontalAlignment: TextInput.AlignHCenter
                        text: Math.max(1, pdfView.currentPage + 1).toString()
                        validator: IntValidator { bottom: 1; top: Math.max(1, pdfDocument.pageCount) }
                        onAccepted: { pdfView.goToPage(Math.max(0, Math.min(pdfDocument.pageCount - 1, Number(text) - 1))); focus = false }
                    }
                    ToolButton { text: "⇥"; enabled: pdfView.currentPage + 1 < pdfDocument.pageCount; onClicked: pdfView.goToPage(pdfView.currentPage + 1); ToolTip.visible: hovered; ToolTip.text: "Next page" }
                    ToolButton { text: "−"; onClicked: pdfWindow.setManualScale(pdfView.renderScale / 1.15); ToolTip.visible: hovered; ToolTip.text: "Zoom out" }
                    ToolButton { text: "+"; onClicked: pdfWindow.setManualScale(pdfView.renderScale * 1.15); ToolTip.visible: hovered; ToolTip.text: "Zoom in" }
                    ToolButton { text: "↔"; checkable: true; checked: pdfWindow.fitMode === "width"; onClicked: { pdfWindow.fitMode = "width"; pdfWindow.applyFit() } ToolTip.visible: hovered; ToolTip.text: "Fit width" }
                    ToolButton { text: "▣"; checkable: true; checked: pdfWindow.fitMode === "page"; onClicked: { pdfWindow.fitMode = "page"; pdfWindow.applyFit() } ToolTip.visible: hovered; ToolTip.text: "Fit page" }
                    ToolButton { text: "1:1"; checkable: true; checked: pdfWindow.fitMode === "actual"; onClicked: { pdfWindow.fitMode = "actual"; pdfWindow.applyFit() } ToolTip.visible: hovered; ToolTip.text: "Actual size" }
                    ToolButton { text: "↺"; onClicked: { pdfView.pageRotation = (pdfView.pageRotation + 270) % 360; Qt.callLater(pdfWindow.applyFit) } ToolTip.visible: hovered; ToolTip.text: "Rotate left" }
                    ToolButton { text: "↻"; onClicked: { pdfView.pageRotation = (pdfView.pageRotation + 90) % 360; Qt.callLater(pdfWindow.applyFit) } ToolTip.visible: hovered; ToolTip.text: "Rotate right" }
                    ToolButton { text: "↗"; onClicked: appController.openExternalCopy(pdfWindow.sourceUrl); ToolTip.visible: hovered; ToolTip.text: "Open in default PDF application" }
                    ToolButton { text: "×"; onClicked: pdfWindow.close(); ToolTip.visible: hovered; ToolTip.text: "Close" }
                }
            }

            Item {
                id: viewport
                z: 1
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                onWidthChanged: resizeFit.restart()
                onHeightChanged: resizeFit.restart()
                Timer { id: resizeFit; interval: 80; onTriggered: { if (pdfWindow.fitMode !== "custom") pdfWindow.applyFit() } }
                PdfMultiPageView {
                    id: pdfView
                    anchors.fill: parent
                    clip: true
                    document: pdfDocument
                    searchString: searchField.text
                }
                BusyIndicator {
                    anchors.centerIn: parent
                    running: pdfDocument.status === PdfDocument.Loading
                    visible: running
                }
                Label {
                    anchors.centerIn: parent
                    width: Math.min(parent.width - 40, 520)
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    visible: pdfDocument.status === PdfDocument.Error
                    text: "This PDF could not be rendered internally. Use ↗ to open it in the default application."
                    color: "#ff9a9a"
                }
            }

            Rectangle {
                z: 20
                Layout.fillWidth: true
                Layout.preferredHeight: 32
                color: "#1b212a"
                border.color: "#303a49"
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 12
                    Label { text: pdfDocument.pageCount > 0 ? ((pdfView.currentPage + 1) + " / " + pdfDocument.pageCount + " pages") : "Loading PDF…"; color: pdfWindow.colors.muted || "#9da8b8"; font.pixelSize: 10 }
                    Label { text: Math.round(pdfView.renderScale * 100) + "% · " + (pdfWindow.fitMode === "custom" ? "Custom" : (pdfWindow.fitMode === "width" ? "Fit width" : (pdfWindow.fitMode === "page" ? "Fit page" : "Actual size"))); color: pdfWindow.colors.muted || "#9da8b8"; font.pixelSize: 10 }
                    Item { Layout.fillWidth: true }
                    Label { text: "Verified session copy · read-only"; color: "#74d9ae"; font.pixelSize: 10 }
                }
            }
        }
    }

    Shortcut { sequences: [StandardKey.Find]; onActivated: searchField.forceActiveFocus() }
    Shortcut { sequence: "PageUp"; onActivated: pdfView.goToPage(Math.max(0, pdfView.currentPage - 1)) }
    Shortcut { sequence: "PageDown"; onActivated: pdfView.goToPage(Math.min(pdfDocument.pageCount - 1, pdfView.currentPage + 1)) }
    Shortcut { sequence: "Escape"; onActivated: pdfWindow.close() }
}
