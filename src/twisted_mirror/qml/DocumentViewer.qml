import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import QtQuick.Window

Window {
    id: documentWindow
    required property var documentController
    required property var appController
    readonly property var colors: appController ? (appController.settings.appearance_colors || ({})) : ({})
    property bool dirty: false
    property bool loadingContent: false
    property bool closeAfterDiscard: false

    width: 1040
    height: 760
    minimumWidth: 620
    minimumHeight: 430
    color: documentWindow.colors.background || "#111419"
    title: (documentController.title || "Document") + " — Twisted Mirror"

    function syncContent() {
        loadingContent = true
        editor.text = documentController.content || ""
        loadingContent = false
        dirty = false
    }

    function invalidate() {
        dirty = false
        documentController.clearDocument()
        close()
    }

    function openFor(url) {
        if (!documentController.openDocument(url))
            return
        syncContent()
        show()
        raise()
        requestActivate()
    }

    onClosing: function(close) {
        if (dirty && documentController.editable) {
            close.accepted = false
            discardDialog.open()
        }
    }

    Connections {
        target: documentController
        function onDocumentChanged() { documentWindow.syncContent() }
        function onDocumentSaved() { documentWindow.dirty = false }
    }

    Rectangle {
        anchors.fill: parent
        color: documentWindow.colors.background || "#111419"
        ColumnLayout {
            anchors.fill: parent
            spacing: 0

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 48
                color: documentWindow.colors.panel || "#202631"
                border.color: documentWindow.colors.line || "#394354"
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 9
                    spacing: 7
                    Label {
                        text: documentController.kind === "ebook" ? "▤" : (documentController.kind === "rtf" ? "R" : "≡")
                        color: documentWindow.colors.accent || "#8da7ff"
                        font.pixelSize: 20
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0
                        Label { Layout.fillWidth: true; text: documentController.title; color: documentWindow.colors.text || "#e8edf5"; font.weight: Font.DemiBold; elide: Text.ElideMiddle }
                        Label { Layout.fillWidth: true; text: documentController.editable ? "Editable text copy" : (documentController.kind === "rtf" ? "Read-only RTF text view" : "Read-only ebook"); color: documentWindow.colors.muted || "#9da8b8"; font.pixelSize: 10 }
                    }
                    ToolButton {
                        text: "↗"
                        onClicked: appController.openExternalCopy(documentController.sourceUrl)
                        ToolTip.visible: hovered
                        ToolTip.text: "Open in default application"
                    }
                    ToolButton {
                        visible: documentController.editable
                        text: "▣"
                        enabled: !documentWindow.loadingContent
                        onClicked: saveCopyDialog.open()
                        ToolTip.visible: hovered
                        ToolTip.text: "Save an edited copy"
                    }
                    ToolButton {
                        text: "×"
                        onClicked: documentWindow.close()
                        ToolTip.visible: hovered
                        ToolTip.text: "Close"
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                spacing: 0

                Rectangle {
                    visible: documentController.chapterTitles.length > 1
                    Layout.preferredWidth: 215
                    Layout.fillHeight: true
                    color: "#171c24"
                    border.color: "#303a49"
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 8
                        spacing: 6
                        Label { text: "CHAPTERS"; color: documentWindow.colors.accent || "#8da7ff"; font.pixelSize: 10; font.weight: Font.DemiBold }
                        ListView {
                            id: chapterList
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            clip: true
                            model: documentController.chapterTitles
                            currentIndex: documentController.chapterIndex
                            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
                            delegate: ItemDelegate {
                                required property string modelData
                                required property int index
                                width: chapterList.width
                                text: (index + 1) + ". " + modelData
                                highlighted: index === documentController.chapterIndex
                                onClicked: documentController.selectChapter(index)
                                ToolTip.visible: hovered && implicitContentWidth > width
                                ToolTip.text: modelData
                            }
                        }
                    }
                }

                ScrollView {
                    id: documentScroll
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    ScrollBar.vertical.policy: ScrollBar.AsNeeded
                    ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                    TextArea {
                        id: editor
                        width: documentScroll.availableWidth
                        height: Math.max(documentScroll.height, contentHeight + topPadding + bottomPadding)
                        padding: 24
                        readOnly: !documentController.editable
                        selectByMouse: true
                        wrapMode: TextEdit.Wrap
                        textFormat: TextEdit.PlainText
                        color: documentWindow.colors.text || "#e8edf5"
                        selectionColor: "#596da8"
                        selectedTextColor: "#ffffff"
                        font.family: documentController.kind === "text" ? "monospace" : "sans-serif"
                        font.pixelSize: documentController.kind === "text" ? 13 : 15
                        background: Rectangle { color: "#12161c" }
                        onTextChanged: {
                            if (!documentWindow.loadingContent && documentController.editable)
                                documentWindow.dirty = true
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 32
                color: "#1b212a"
                border.color: "#303a49"
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 12
                    anchors.rightMargin: 12
                    spacing: 16
                    Label { text: documentController.encoding; color: documentWindow.colors.muted || "#9da8b8"; font.pixelSize: 10 }
                    Label { text: documentController.newlineStyle; color: documentWindow.colors.muted || "#9da8b8"; font.pixelSize: 10 }
                    Label { visible: documentController.chapterTitles.length > 1; text: (documentController.chapterIndex + 1) + " / " + documentController.chapterTitles.length; color: documentWindow.colors.muted || "#9da8b8"; font.pixelSize: 10 }
                    Item { Layout.fillWidth: true }
                    Label { text: documentWindow.dirty ? "Edited · save a copy" : "Verified session copy"; color: documentWindow.dirty ? "#f0bc64" : "#74d9ae"; font.pixelSize: 10 }
                }
            }
        }
    }

    FileDialog {
        id: saveCopyDialog
        title: "Save edited text copy"
        fileMode: FileDialog.SaveFile
        nameFilters: ["Text files (*.txt *.md *.log *.csv *.json *.xml *.yaml *.yml *.ini *.cfg)", "All files (*)"]
        onAccepted: documentController.saveDocumentCopy(selectedFile, editor.text)
    }

    Dialog {
        id: discardDialog
        title: "Unsaved text edits"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(430, documentWindow.width - 40)
        standardButtons: Dialog.Discard | Dialog.Cancel
        onDiscarded: {
            documentWindow.dirty = false
            documentWindow.close()
        }
        contentItem: Label {
            padding: 16
            text: "The editor contains unsaved changes. Discard them and close?"
            color: documentWindow.colors.text || "#e8edf5"
            wrapMode: Text.Wrap
        }
    }
}
