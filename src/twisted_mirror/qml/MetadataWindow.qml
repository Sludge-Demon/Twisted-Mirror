import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import QtQuick.Window

Window {
    id: metadataWindow
    property var editor
    property var appController
    property string focusedCapsuleId: ""
    width: appController ? appController.settings.metadata_window_width : 1120
    height: appController ? appController.settings.metadata_window_height : 720
    minimumWidth: 760
    minimumHeight: 520
    title: (editor ? editor.formatLabel : "Host") + " Metadata Editor" + (editor && editor.dirty ? " *" : "")
    color: "#111419"

    function openFor(url, chunkIndex) {
        editor.openFile(url)
        if (!editor.loaded) return
        metadataTabs.currentIndex = editor.native && (chunkIndex === undefined || chunkIndex < 0) ? 0 : 1
        if (editor.native) {
            nativeKey.currentIndex = editor.fieldRows.length ? 0 : -1
            nativeValue.text = editor.fieldRows.length ? editor.fieldRows[0].value : ""
        }
        focusedCapsuleId = ""
        if (chunkIndex !== undefined && chunkIndex >= 0) {
            editor.select(chunkIndex)
            var rows = editor.chunkRows
            if (rows && chunkIndex < rows.length)
                focusedCapsuleId = rows[chunkIndex].capsuleId || ""
            chunkList.currentIndex = chunkIndex
            chunkList.positionViewAtIndex(chunkIndex, ListView.Center)
        }
        show()
        raise()
        requestActivate()
    }

    function refreshEditor() {
        if (!editor) return
        var value = editor.selectedText
        if (!keywordField.activeFocus) keywordField.text = value.keyword || ""
        if (!textValue.activeFocus) textValue.text = value.text || ""
    }

    onClosing: function(close) {
        if (appController)
            appController.saveMetadataWindowState(width, height)
    }

    Connections {
        target: editor
        function onChanged() { metadataWindow.refreshEditor() }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 14
        spacing: 10

        RowLayout {
            Layout.fillWidth: true
            Label {
                Layout.fillWidth: true
                text: editor ? editor.sourcePath : "No host loaded"
                color: "#e8edf5"
                elide: Text.ElideMiddle
            }
            Button { text: "Add Text"; visible: editor && !editor.native; enabled: editor && editor.loaded; onClicked: addDialog.open() }
            Button { text: "Import Chunk"; visible: editor && !editor.native; enabled: editor && editor.loaded; onClicked: importDialog.open() }
            Button { text: "Export Chunk"; visible: editor && !editor.native; enabled: editor && editor.selectedIndex >= 0; onClicked: exportDialog.open() }
            Button { text: "Save As"; enabled: editor && editor.loaded && !editor.readonlyReason; onClicked: saveDialog.open() }
        }

        TabBar {
            id: metadataTabs
            Layout.fillWidth: true
            visible: editor && editor.native
            TabButton { text: "Fields" }
            TabButton { text: "Structure" }
            TabButton { text: "Capsules" }
            onCurrentIndexChanged: if (currentIndex === 2) {
                var rows = editor.chunkRows
                for (var i = 0; i < rows.length; i++) {
                    if (rows[i].capsuleId) {
                        editor.select(i)
                        chunkList.currentIndex = i
                        chunkList.positionViewAtIndex(i, ListView.Center)
                        break
                    }
                }
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            visible: editor && editor.native && metadataTabs.currentIndex === 0
            Label { Layout.fillWidth: true; text: editor ? (editor.readonlyReason || "Select a field, edit its value, and stage the change. Save As writes a validated copy.") : ""; color: "#9da8b8"; wrapMode: Text.Wrap }
            ComboBox {
                id: nativeKey
                Layout.fillWidth: true
                model: editor ? editor.fieldRows : []
                textRole: "key"
                onCurrentIndexChanged: if (nativeValue) nativeValue.text = (model[currentIndex] || {}).value || ""
                onActivated: if (nativeValue) nativeValue.text = (model[currentIndex] || {}).value || ""
            }
            ScrollView {
                Layout.fillWidth: true; Layout.fillHeight: true; clip: true
                TextArea {
                    id: nativeValue
                    placeholderText: "Select a field first"
                    wrapMode: TextEdit.Wrap
                    selectByMouse: true
                    enabled: editor && nativeKey.currentIndex >= 0
                    readOnly: !editor || Boolean(editor.readonlyReason) || !Boolean((nativeKey.model[nativeKey.currentIndex] || {}).editable)
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Button {
                    text: "Stage field"
                    enabled: nativeValue.enabled && !nativeValue.readOnly
                    onClicked: {
                        var entry = nativeKey.model[nativeKey.currentIndex]
                        if (entry) editor.setField(entry.key, nativeValue.text)
                    }
                }
                Item { Layout.fillWidth: true }
                TextField { id: customTag; visible: editor && editor.formatLabel === "FLAC"; placeholderText: "Custom FLAC tag" }
                Button {
                    text: "Add tag"; visible: customTag.visible
                    enabled: editor && !editor.readonlyReason && customTag.text.length > 0
                    onClicked: { editor.setField(customTag.text, nativeValue.text); customTag.clear() }
                }
            }
        }
        Connections {
            target: editor
            function onChanged() {
                var entry = nativeKey.currentIndex >= 0 ? nativeKey.model[nativeKey.currentIndex] : null
                if (!nativeValue.activeFocus) nativeValue.text = entry ? entry.value : ""
            }
        }

        SplitView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            orientation: Qt.Horizontal
            visible: !editor || !editor.native || metadataTabs.currentIndex !== 0

            Rectangle {
                SplitView.preferredWidth: metadataWindow.width * 0.58
                SplitView.minimumWidth: 430
                color: "#161b22"
                border.color: "#394354"
                radius: 8

                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 1
                    spacing: 0
                    Rectangle {
                        Layout.fillWidth: true
                        Layout.preferredHeight: 34
                        color: "#252c37"
                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 10
                            anchors.rightMargin: 10
                            Label { Layout.preferredWidth: 42; text: "#"; color: "#9da8b8" }
                            Label { Layout.preferredWidth: 60; text: "Type"; color: "#9da8b8" }
                            Label { Layout.preferredWidth: 95; text: "Length"; color: "#9da8b8" }
                            Label { Layout.preferredWidth: 88; text: "CRC"; color: "#9da8b8" }
                            Label { Layout.fillWidth: true; text: "Keyword / purpose"; color: "#9da8b8" }
                        }
                    }
                    ListView {
                        id: chunkList
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        clip: true
                        model: editor ? editor.chunkRows : []
                        currentIndex: editor ? editor.selectedIndex : -1
                        delegate: Rectangle {
                            required property var modelData
                            required property int index
                            width: chunkList.width
                            visible: !editor.native || metadataTabs.currentIndex !== 2 || !!modelData.capsuleId
                            height: visible ? 34 : 0
                            color: index === chunkList.currentIndex ? "#34415a"
                                 : (metadataWindow.focusedCapsuleId.length > 0 && modelData.capsuleId === metadataWindow.focusedCapsuleId
                                    ? "#26344b" : (index % 2 ? "#191f28" : "#151a21"))
                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 10
                                anchors.rightMargin: 10
                                Label { Layout.preferredWidth: 42; text: modelData.index; color: "#cfd7e4" }
                                Label { Layout.preferredWidth: 60; text: modelData.type; color: modelData.protected ? "#8da7ff" : "#e8edf5"; font.family: "monospace" }
                                Label { Layout.preferredWidth: 95; text: Number(modelData.length).toLocaleString(); color: "#cfd7e4" }
                                Label { Layout.preferredWidth: 88; text: modelData.crc; color: modelData.crc === "invalid" ? "#ff8f8f" : "#8fcaa7" }
                                Label { Layout.fillWidth: true; text: modelData.summary; color: "#9da8b8"; elide: Text.ElideRight }
                            }
                            MouseArea {
                                anchors.fill: parent
                                onClicked: { chunkList.currentIndex = index; editor.select(index) }
                            }
                        }
                        ScrollBar.vertical: ScrollBar {}
                    }
                }
            }

            Rectangle {
                SplitView.fillWidth: true
                SplitView.minimumWidth: 300
                color: "#191e26"
                border.color: "#394354"
                radius: 8
                ColumnLayout {
                    anchors.fill: parent
                    anchors.margins: 14
                    spacing: 10
                    Label {
                        Layout.fillWidth: true
                        text: editor && editor.selectedRow.type ? editor.selectedRow.type : "Select a record"
                        color: "#e8edf5"
                        font.pixelSize: 16
                        font.weight: Font.DemiBold
                    }
                    Label {
                        Layout.fillWidth: true
                        text: editor && editor.native
                              ? (editor.readonlyReason || "Structural and capsule records are read-only. Editable metadata is under Fields.")
                              : editor && editor.selectedRow.protected
                              ? "Critical and Twisted Mirror chunks are protected from edits."
                              : "Ancillary metadata can be edited, reordered, exported, or removed."
                        color: "#9da8b8"
                        wrapMode: Text.Wrap
                    }
                    Label { text: "Keyword"; color: "#9da8b8"; visible: !editor.native }
                    TextField {
                        id: keywordField
                        Layout.fillWidth: true
                        visible: !editor.native
                        enabled: !!(editor && editor.selectedText.type && editor.selectedRow.editable)
                    }
                    Label { text: "Text value"; color: "#9da8b8"; visible: !editor.native }
                    TextArea {
                        id: textValue
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        visible: !editor.native
                        enabled: !!(editor && editor.selectedText.type && editor.selectedRow.editable)
                        wrapMode: TextEdit.Wrap
                        selectByMouse: true
                        background: Rectangle { color: "#10141a"; border.color: "#394354"; radius: 5 }
                    }
                    RowLayout {
                        Layout.fillWidth: true
                        Button {
                            text: "Apply Text"
                            visible: !editor.native
                            enabled: textValue.enabled
                            onClicked: editor.updateSelectedText(keywordField.text, textValue.text)
                        }
                        Button {
                            text: "Raw Hex"
                            enabled: !!(editor && (editor.native ? editor.selectedIndex >= 0 : editor.selectedRow.editable))
                            onClicked: { rawValue.text = editor.selectedRawHex(); rawDialog.open() }
                        }
                        Item { Layout.fillWidth: true }
                        Button { text: "↑"; visible: !editor.native; enabled: !!(editor && editor.selectedRow.editable); onClicked: editor.moveSelected(-1) }
                        Button { text: "↓"; visible: !editor.native; enabled: !!(editor && editor.selectedRow.editable); onClicked: editor.moveSelected(1) }
                        Button { text: "Delete"; visible: !editor.native; enabled: !!(editor && editor.selectedRow.editable); onClicked: editor.deleteSelected() }
                    }
                }
            }
        }

        Label {
            Layout.fillWidth: true
            text: "Save As validates the edited host and leaves the original in place. Metadata editing is not secure redaction."
            color: "#7f8b9d"
            font.pixelSize: 11
            wrapMode: Text.Wrap
        }
    }

    Dialog {
        id: addDialog
        anchors.centerIn: parent
        modal: true
        title: "Add PNG text metadata"
        width: 520
        standardButtons: Dialog.Ok | Dialog.Cancel
        onAccepted: editor.addText(addType.currentText, addKeyword.text, addValue.text)
        ColumnLayout {
            width: parent.width
            ComboBox { id: addType; Layout.fillWidth: true; model: ["iTXt", "tEXt", "zTXt"] }
            TextField { id: addKeyword; Layout.fillWidth: true; placeholderText: "Keyword (1–79 Latin-1 bytes)" }
            TextArea { id: addValue; Layout.fillWidth: true; Layout.preferredHeight: 180; placeholderText: "Text value"; wrapMode: TextEdit.Wrap }
        }
    }

    Dialog {
        id: rawDialog
        anchors.centerIn: parent
        modal: true
        title: "Raw ancillary chunk data"
        width: Math.min(760, metadataWindow.width - 50)
        height: Math.min(560, metadataWindow.height - 50)
        standardButtons: editor && editor.native ? Dialog.Close : Dialog.Ok | Dialog.Cancel
        onAccepted: if (!editor.native) editor.updateSelectedRaw(rawValue.text)
        TextArea {
            id: rawValue
            anchors.fill: parent
            font.family: "monospace"
            wrapMode: TextEdit.WrapAnywhere
            selectByMouse: true
            readOnly: editor && editor.native
        }
    }

    FileDialog {
        id: importDialog
        title: "Import encoded PNG chunk"
        fileMode: FileDialog.OpenFile
        nameFilters: ["PNG chunk files (*.chunk *.bin)", "All files (*)"]
        onAccepted: editor.importChunk(selectedFile)
    }
    FileDialog {
        id: exportDialog
        title: "Export encoded PNG chunk"
        fileMode: FileDialog.SaveFile
        defaultSuffix: "chunk"
        onAccepted: editor.exportSelected(selectedFile)
    }
    FileDialog {
        id: saveDialog
        title: "Save edited host"
        fileMode: FileDialog.SaveFile
        defaultSuffix: editor ? editor.fileSuffix : ""
        nameFilters: [editor && editor.fileSuffix ? ("Host file (*." + editor.fileSuffix + ")") : "All files (*)"]
        onAccepted: editor.saveAs(selectedFile)
    }
}
