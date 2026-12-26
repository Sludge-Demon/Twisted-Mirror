import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts
import QtQuick.Window
import QtMultimedia
import QtQml.Models

ApplicationWindow {
    id: root
    width: controller.settings.window_width || 1280
    height: controller.settings.window_height || 840
    minimumWidth: 1080
    minimumHeight: 680
    visible: true
    title: "Twisted Mirror"
    color: root.scheme.background || "#111419"

    property var schemePreview: ({})
    readonly property var scheme: Object.keys(schemePreview).length ? schemePreview : (controller.settings.appearance_colors || ({}))
    readonly property color panelColor: scheme.panel || "#191e26"
    readonly property color panelRaised: scheme.raised || "#222936"
    readonly property color lineColor: scheme.line || "#394354"
    readonly property color textColor: scheme.text || "#e8edf5"
    readonly property color mutedColor: scheme.muted || "#9da8b8"
    readonly property color accentColor: scheme.accent || "#8da7ff"
    readonly property color selectionColor: scheme.selection || accentColor
    readonly property color checkColor: scheme.check || selectionColor
    readonly property int effectDuration: Math.max(0, controller.settings.animation_duration_ms || 0)
    property bool pendingAppend: false
    property bool pendingRemoveAll: false
    property string pendingExtractScope: ""
    property var pendingExtractIds: []
    property string unifiedPasswordDraft: ""
    property string passwordHost: controller.hostFileUrl.toString()
    onPasswordHostChanged: { unifiedPasswordDraft = ""; revealClearGeneration += 1; gridContextEpoch += 1 }
    readonly property bool editingText: activeFocusItem && (activeFocusItem instanceof TextInput || activeFocusItem instanceof TextEdit)
    readonly property bool layoutShortcutsEnabled: controller.targetGridVisible && controller.layoutEditable && !targetPane.passwordInputActive && !editingText &&
        !settingsDialog.opened && !noticeDialog.opened && !folderNameDialog.opened && !moveDialog.opened && !duplicateDialog.opened && !layoutLeaveDialog.opened && !layoutRebaseDialog.opened
    readonly property bool pendingTreeShortcutsEnabled: controller.pendingTreeReady && controller.targetGridVisible &&
        root.contextInputScopeActive && !targetPane.passwordInputActive && !editingText && !controller.operationActive
    // Route all grid menus through one owner; a new valid Grid gesture can
    // open one menu, and a Focus-return gesture never enters this function.
    property int gridContextEpoch: 0
    property string focusRightOwner: ""
    readonly property bool targetGridActive: controller.targetGridVisible
    readonly property bool contextInputScopeActive: !settingsDialog.opened && !noticeDialog.opened && !folderNameDialog.opened &&
        !moveDialog.opened && !duplicateDialog.opened && !appearanceDialog.opened &&
        !embedModeDialog.opened && !contextUnlockDialog.opened && !protectionDialog.opened &&
        !lockRippleDialog.opened && !externalBatchDialog.opened && !dissolveDialog.opened && !layoutLeaveDialog.opened && !layoutRebaseDialog.opened &&
        !openTargetsMenu.opened && !genericTargetsMenu.opened
    function beginRightReturn() {
        focusRightOwner = ""
        gridContextEpoch += 1
        controller.contextGuard.begin()
        closeGridContextMenu()
        return gridContextEpoch
    }
    function commitRightReturn() {
        controller.contextGuard.commit()
    }
    function retireFocusRight(owner) {
        // An async mode change or popup hide may happen while a press is held.
        // Consume any later release/re-targeting after that exposure as well.
        if (focusRightOwner === owner) {
            beginRightReturn()
            commitRightReturn()
        }
    }
    function canOpenGridContext(epoch, host) {
        return contextInputScopeActive && controller.targetGridVisible && epoch === gridContextEpoch &&
            host === passwordHost && !controller.contextGuard.isBlocked()
    }
    onTargetGridActiveChanged: {
        gridContextEpoch += 1
        if (targetGridActive)
            retireFocusRight("inline")
    }
    property var activeGridContextMenu: null
    property int gridContextMenuGeneration: 0
    readonly property string activeGridContextMenuName: activeGridContextMenu
        && activeGridContextMenu.opened ? activeGridContextMenu.objectName : ""
    function showGridContextMenu(menu, epoch, host) {
        if (!canOpenGridContext(epoch, host)) return
        if (activeGridContextMenu === menu && menu.opened)
            return
        if (activeGridContextMenu)
            activeGridContextMenu.close()
        activeGridContextMenu = menu
        gridContextMenuGeneration += 1
        menu.popup()
    }
    function closeGridContextMenu() {
        if (activeGridContextMenu)
            activeGridContextMenu.close()
    }
    function gridContextMenuClosed(menu) {
        if (activeGridContextMenu === menu)
            activeGridContextMenu = null
    }
    function focusedRevealOperationName(milliseconds) {
        // Keep the tooltip faithful to the persisted interval, including
        // fractional seconds from an older or externally edited settings file.
        var digits = milliseconds % 1000 === 0 ? 0
            : (milliseconds % 100 === 0 ? 1 : (milliseconds % 10 === 0 ? 2 : 3))
        return "Decode and reveal in focused mode with " +
            Number(milliseconds / 1000).toLocaleString(Qt.locale(), "f", digits) + " s pause"
    }
    function requestLockSelection() {
        if (controller.lockRippleCount > 0) lockRippleDialog.open()
        else controller.lockSelectedCapsules()
    }
    function requestUnlock(password) {
        if (password.length) {
            pendingContextOpen = ""
            controller.unlockMatching(password, pendingExtractScope.length === 0)
            root.unifiedPasswordDraft = ""
        } else openRevealPanel()
    }
    function newFolder() { folderNameDialog.token = ""; folderNameField.clear(); folderNameDialog.open() }
    function requestPaste() {
        if (controller.pasteLayoutSelection() === "copy") {
            duplicatePassword.clear(); duplicateConfirmation.clear()
            duplicateDialog.open()
        }
    }
    function openExternalSelection(index) {
        contextActionIndex = index
        if ((controller.currentTargetIsCapsule ? controller.selectedCapsuleCount : controller.selectedPendingTargetCount) > 8)
            externalBatchDialog.open()
        else controller.openSelectionExternal(index)
    }
    function openIndependentViewer(url, kind, name) {
        if (kind === "image") {
            independentImage.sourceUrl = url
            independentImage.displayName = name
            independentImage.show(); independentImage.raise(); independentImage.requestActivate()
        } else if (kind === "text" || kind === "rtf" || kind === "ebook")
            documentWindow.openFor(url)
        else if (kind === "pdf") pdfWindow.openFor(url, name)
        else if (kind === "audio") audioWindow.openFor(url, name)
        else if (kind === "video") videoWindow.openFor(url, name)
        else {
            noticeDialog.title = "Internal viewer"
            noticeDialog.messageText = "This format is not supported by the internal viewer. Use Open in Default Software or Extract."
            noticeDialog.open()
        }
    }
    property bool extractDialogAll: false
    property bool revealPanelOpen: false
    property int previousConsoleIndex: 0
    property int revealClearGeneration: 0
    property int contextActionIndex: -1
    property string pendingContextOpen: ""
    property real revealSoundScale: 1.0

    function assetGlyph(kind, encrypted, unlocked, status) {
        if (status === "corrupt") return "⚠"
        if (encrypted && !unlocked) return "🔒"
        if (kind === "text") return "≡"
        if (kind === "rtf") return "R"
        if (kind === "ebook") return "▤"
        if (kind === "pdf") return "▥"
        if (kind === "djvu") return "DJ"
        if (kind === "audio") return "♫"
        if (kind === "video") return "▶"
        if (kind === "archive") return "▣"
        if (kind === "office") return "▤"
        if (kind === "generic") return "◇"
        if (kind === "folder") return "📁"
        if (kind === "image") return "▧"
        return "◇"
    }

    function openCurrentFocus() {
        var kind = controller.currentTargetKind
        if (kind === "image") {
            focusWindow.show()
            focusWindow.raise()
            focusWindow.requestActivate()
        } else if (kind === "text" || kind === "rtf" || kind === "ebook") {
            documentWindow.openFor(controller.targetSource)
        } else if (kind === "pdf") {
            pdfWindow.openFor(controller.targetSource, controller.targetTitle)
        } else if (kind === "audio") {
            audioWindow.openFor(controller.targetSource, controller.targetTitle)
        } else if (kind === "video") {
            videoWindow.openFor(controller.targetSource, controller.targetTitle)
        } else if (kind === "djvu" || kind === "archive" || kind === "office") {
            controller.openCurrentExternal()
        } else if (kind === "generic") {
            noticeDialog.title = "Generic target"
            noticeDialog.messageText = "Generic files are extract-only. Use Extract to save the original file."
            noticeDialog.open()
        } else {
            noticeDialog.title = "Open target"
            noticeDialog.messageText = "Reveal this target before opening it internally."
            noticeDialog.open()
        }
    }

    palette.window: panelColor
    palette.windowText: textColor
    palette.base: "#12161c"
    palette.alternateBase: panelRaised
    palette.text: textColor
    palette.button: "#2a3240"
    palette.buttonText: textColor
    palette.highlight: accentColor
    palette.highlightedText: "#10141a"
    palette.placeholderText: mutedColor

    Component.onCompleted: {
        if (controller.settings.window_x >= 0) root.x = controller.settings.window_x
        if (controller.settings.window_y >= 0) root.y = controller.settings.window_y
    }
    property bool layoutCloseApproved: false
    onClosing: function(close) {
        if (!root.layoutCloseApproved && !controller.requestWindowClose()) {
            close.accepted = false
            return
        }
        var ratio = imageSplit.width > 0 ? hostPane.width / imageSplit.width : 0.5
        controller.saveUiState(width, height, x, y, ratio)
    }

    function beginEmbed() {
        if (controller.hasCapsule)
            embedModeDialog.open()
        else {
            pendingAppend = false
            continueEmbed()
        }
    }

    function continueEmbed() {
        chooseEmbedOutput()
    }

    function chooseEmbedOutput() {
        var suggested = controller.suggestedEmbedUrl(pendingAppend)
        if (controller.hasEmbeddedOutputFolder)
            controller.embed(suggested, "", "", pendingAppend)
        else {
            embedFileDialog.currentFile = suggested
            embedFileDialog.open()
        }
    }

    function unlockCurrent(password) {
        pendingContextOpen = ""
        controller.unlockCapsule(controller.capsuleIndex, password, pendingExtractScope.length === 0)
    }

    function beginContextUnlock(index) {
        controller.setContextTarget(index, false)
        contextActionIndex = index
        contextUnlockPassword.clear()
        contextUnlockDialog.open()
    }

    function focusContextTarget(index, externally) {
        controller.setContextTarget(index, true)
        if (!controller.currentCapsuleRevealed) {
            pendingContextOpen = externally ? "external" : "internal"
            controller.revealCapsuleAt(index)
        } else if (externally) {
            controller.openCurrentExternal()
        } else {
            openCurrentFocus()
        }
    }

    function openContextSelection(index) {
        controller.prepareContextTarget(index)
        contextActionIndex = index
        if (!controller.selectedCapsulesAllRevealed) {
            pendingContextOpen = "selection"
            controller.revealSelected()
            return
        }
        if (controller.startSelectedViewer(index))
            openCurrentFocus()
        else
            openCurrentFocus()
    }

    function externalOnly(kind) {
        return kind === "archive" || kind === "office" || kind === "djvu"
    }

    function openHostViewer() {
        if (controller.hostKind === "pdf")
            pdfWindow.openFor(controller.hostFileUrl, controller.hostTitle)
        else if (controller.hostKind === "audio")
            audioWindow.openFor(controller.hostFileUrl, controller.hostTitle)
        else if (controller.hostKind === "video")
            videoWindow.openFor(controller.hostFileUrl, controller.hostTitle)
    }

    function openRevealPanel(scoped) {
        if (!revealPanelOpen && bottomTabs.currentIndex >= 0 && bottomTabs.currentIndex < 4)
            previousConsoleIndex = bottomTabs.currentIndex
        revealClearGeneration += 1
        revealPanelOpen = true
        bottomTabs.currentIndex = 4
    }

    function closeRevealPanel(cancelPending) {
        if (!revealPanelOpen)
            return
        revealPanelOpen = false
        unifiedPasswordDraft = ""
        revealClearGeneration += 1
        bottomTabs.currentIndex = Math.max(0, Math.min(3, previousConsoleIndex))
        if (cancelPending)
            pendingExtractScope = ""
    }

    function beginExtract(all) {
        if (!all && controller.selectedCapsuleCount === 0) {
            noticeDialog.title = "Nothing selected"
            noticeDialog.messageText = "Select one or more embedded targets in Grid view first."
            noticeDialog.open()
            return
        }
        pendingExtractScope = all ? "all" : "selected"
        pendingExtractIds = controller.selectedCapsuleIds.slice()
        var locked = all ? controller.lockedCapsuleCount : controller.selectedLockedCapsuleCount
        if (locked > 0) {
            openRevealPanel(!all)
            return
        }
        continueExtract()
    }

    function continueExtract() {
        var extractAll = pendingExtractScope === "all"
        pendingExtractScope = ""
        if (controller.hasExtractedOutputFolder) {
            if (extractAll)
                controller.extractAllToFolder(controller.extractedOutputFolderUrl)
            else
                controller.extractIdsToFolder(root.pendingExtractIds, controller.extractedOutputFolderUrl)
        } else {
            extractDialogAll = extractAll
            extractFolderDialog.open()
        }
    }

    function beginRemove(all) {
        if (!all && controller.selectedCapsuleCount === 0) {
            noticeDialog.title = "Nothing selected"
            noticeDialog.messageText = "Select one or more embedded targets in Grid view first."
            noticeDialog.open()
            return
        }
        pendingRemoveAll = all
        chooseRemoveOutput()
    }

    function chooseRemoveOutput() {
        var suggested = controller.suggestedRemoveUrl(controller.capsuleIndex, pendingRemoveAll)
        if (controller.settings.rewrite_original_on_removal) {
            if (pendingRemoveAll)
                controller.removeAllCapsules(controller.hostFileUrl)
            else
                controller.removeSelectedCapsules(controller.hostFileUrl)
        } else if (controller.hasEmbeddedOutputFolder) {
            if (pendingRemoveAll)
                controller.removeAllCapsules(suggested)
            else
                controller.removeSelectedCapsules(suggested)
        }
        else {
            cleanFileDialog.currentFile = suggested
            cleanFileDialog.open()
        }
    }

    function playRevealSound(effect, volumeScale) {
        revealSoundScale = volumeScale === undefined ? 1.0 : volumeScale
        if (!controller.settings.master_sound_enabled || effect === "none")
            return
        if (effect === "crack" && controller.settings.crack_sound_enabled) {
            crackPlayer.stop()
            crackPlayer.play()
        } else if (effect === "fade" && controller.settings.whoosh_sound_enabled) {
            whooshPlayer.stop()
            whooshPlayer.play()
        }
    }

    function playReveal(effect, volumeScale) {
        crackAnimation.stop()
        fadeAnimation.stop()
        targetPane.contentOpacity = 1
        crackEffect.visible = false
        crackEffect.opacity = 1
        crackEffect.progress = 0
        var chosen = effect || controller.settings.animation_style
        root.playRevealSound(chosen, volumeScale)
        if (effectDuration === 0 || chosen === "none")
            return
        if (chosen === "fade")
            fadeAnimation.restart()
        else
            crackAnimation.restart()
    }

    component MirrorButton: Button {
        id: mirrorButton
        property string operationDescription: ""
        property string toolbarCommandId: ""
        implicitHeight: 36
        // Explicit visual widths are allocated from the header's available
        // space, not assumed from the platform's font metrics.
        width: mainToolbarRow.allocatedButtonWidth(implicitWidth)
        leftPadding: root.width < 1160 ? 8 : 12
        rightPadding: leftPadding
        font.pixelSize: 12
        hoverEnabled: true
        Accessible.name: text
        ToolTip.visible: hovered
        ToolTip.text: text + (operationDescription ? " — " + operationDescription : "")
        contentItem: Label {
            text: mirrorButton.text
            font: mirrorButton.font
            color: mirrorButton.palette.buttonText
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
            clip: true
        }
        background: Rectangle {
            radius: 7
            color: parent.down ? "#46536a" : (parent.hovered ? "#354052" : "#29313e")
            border.color: parent.activeFocus ? root.accentColor : "#465164"
            opacity: parent.enabled ? 1 : 0.48
        }
    }

    component BoundedToolTip: ToolTip {
        id: boundedTip
        width: Math.min(implicitWidth, 520, root.width - 40)
        x: parent ? (parent.width - width) / 2 : 0
        y: -height - 3
        delay: 500
        contentItem: Label {
            text: boundedTip.text
            color: boundedTip.palette.toolTipText
            font: boundedTip.font
            wrapMode: Text.WrapAnywhere
            maximumLineCount: Math.max(1, Math.floor((root.height - 50) / 18))
            elide: Text.ElideRight
        }
    }

    component HeaderButton: Button {
        implicitHeight: 30
        leftPadding: 7
        rightPadding: 7
        topPadding: 3
        bottomPadding: 3
        font.pixelSize: 10
    }

    component HeaderIconButton: HeaderButton {
        implicitWidth: 27
        leftPadding: 3
        rightPadding: 3
        font.pixelSize: 14
    }

    component TargetActionButton: HeaderButton {
        property string iconText: ""
        property string fullText: ""
        property string compactText: fullText
        property string minimalText: compactText.length > 0 ? compactText.charAt(0) : ""
        property string operationName: fullText
        property bool forceIcon: false
        property int textTier: 0
        readonly property bool iconMode: forceIcon || controller.settings.target_button_style !== "text"
        text: iconMode ? iconText : (textTier === 0 ? fullText : (textTier === 1 ? compactText : minimalText))
        implicitWidth: iconMode ? 27 : Math.max(27, implicitContentWidth + leftPadding + rightPadding)
        leftPadding: iconMode ? 3 : 6
        rightPadding: iconMode ? 3 : 6
        font.pixelSize: iconMode ? 14 : 9
        ToolTip.visible: hovered
        ToolTip.text: operationName
    }

    component ImagePane: Rectangle {
        id: imagePane
        property string imageSource: ""
        property string previewSource: imageSource
        property string paneTitle: ""
        property string details: ""
        property string placeholder: "Drop an image here"
        property real contentOpacity: 1
        property real zoom: 1
        property int itemCount: 0
        property bool allowFocus: false
        property bool navigationVisible: false
        property bool isTargetPane: false
        property bool capsuleMode: false
        readonly property bool pendingTreeMode: imagePane.isTargetPane && controller.pendingTreeReady
        readonly property bool hasCurrentPendingFile: imagePane.isTargetPane && controller.hasCurrentPendingTarget
        readonly property bool pendingFolderChecked: pendingTreeMode && controller.pendingFolderSelected
        readonly property bool pendingSelection: imagePane.selectionCount > 0 || pendingFolderChecked
        readonly property bool scopeAvailable: imagePane.passwordScopeValue === "current" ? hasCurrentPendingFile :
            imagePane.passwordScopeValue === "selection" ? imagePane.selectionCount > 0 :
            imagePane.passwordScopeValue === "all" || imagePane.passwordScopeValue === "unassigned"
        property bool capsuleEncrypted: false
        property bool capsuleUnlocked: false
        property bool pendingEncryption: false
        property bool passwordAssigned: false
        property bool gridVisible: false
        property int selectionCount: 0
        property bool selectedAllRevealed: false
        property bool revealAllVisible: false
        property bool revealAllRunning: false
        property string assetKind: ""
        readonly property bool narrowHeader: imagePane.isTargetPane && imagePane.width < 620
        readonly property int actionTextTier: imagePane.width < 620 ? 2 : (imagePane.width < 790 ? 1 : 0)
        readonly property bool passwordInputActive: inlinePassword.activeFocus || inlineConfirmation.activeFocus
        property bool passwordScopeReady: false
        property string passwordScopeValue: "current"
        property var cardModel: null
        property string positionText: ""
        // The cached key describes the model/viewport that was actually
        // displayed, not the controller's already-mutated folder during a reset.
        property bool gridViewportReady: false
        property string viewportScopeKey: ""
        property string viewportDisplayedScope: ""
        property bool viewportGridWasVisible: false
        property bool viewportResetPending: false
        property bool viewportRestorePending: false
        property bool viewportDragCommit: false
        property int viewportRestoreEpoch: 0
        // Explicit navigation/reveal targets remain eligible for a size-change
        // correction until the user scrolls or the model/scope changes.
        property string viewportEnsureToken: ""
        property string viewportEnsureScope: ""
        property int viewportEnsureEpoch: -1
        property var viewportMemory: ({})
        property var viewportMemoryKeys: []
        property alias viewportItem: viewport
        signal filesDropped(var fileUrls)
        signal clearRequested()
        signal clearAllRequested()
        signal focusRequested()
        signal previousRequested()
        signal nextRequested()
        signal gridRequested()
        signal unlockRequested(string password)
        signal revealRequested()
        signal extractRequested()
        signal removeRequested()
        signal passwordAssignmentRequested(string password, string confirmation, string scope)
        signal passwordClearRequested()
        signal videoThumbnailRequested(int index)
        signal revealAllRequested()

        onPaneTitleChanged: {
            if (imagePane.pendingEncryption) inlinePassword.clear()
            inlineConfirmation.clear()
        }
        function syncPasswordScope() {
            if (!imagePane.passwordScopeReady)
                return
            passwordScopeModel.setProperty(1, "text", (imagePane.narrowHeader ? "Sel. (" : "Selected (") + imagePane.selectionCount + ")")
            passwordScopeModel.setProperty(0, "scopeAllowed", imagePane.hasCurrentPendingFile)
            passwordScopeModel.setProperty(1, "scopeAllowed", imagePane.selectionCount > 0)
            passwordScopeSync.restart()
        }
        property var organizationDrop: null
        property string draggedName: ""
        property bool dragActive: false
        property point dragPoint: Qt.point(0,0)
        property bool leftGestureArmed: false
        property int leftGestureEpoch: 0
        property var dragSession: null
        property var leftPress: null
        property point leftPressPoint: Qt.point(0,0)
        property bool leftMoved: false
        readonly property bool organizedGrid: imagePane.isTargetPane && imagePane.gridVisible &&
            controller.organizationReady
        function gridColumns() { return Math.max(1, Math.floor(grid.width / grid.cellWidth)) }
        function clampGridY(value) {
            return Math.max(grid.originY, Math.min(grid.originY + Math.max(0,grid.contentHeight-grid.height), value))
        }
        // Capture stable identities and their offsets before Qt discards the
        // old model. A surviving neighboring row can substitute if the first
        // card is deleted; the numeric index is only a final fallback.
        function captureGridViewport() {
            if (grid.count <= 0 || grid.cellHeight <= 0)
                return {anchors:[], row:0, offset:0}
            var columns = gridColumns()
            var y = Math.max(0, clampGridY(grid.contentY) - grid.originY)
            var topLine = Math.floor(y / grid.cellHeight)
            var topRow = Math.min(Math.floor((grid.count - 1) / columns), topLine) * columns
            var anchors = []
            var appendAnchor = function(row) {
                var info = controller.gridRowSnapshot(row)
                if (info.itemId)
                    anchors.push({token:info.itemId, offset:y - Math.floor(row / columns) * grid.cellHeight})
            }
            // Prefer the visible top row, then the following rows, then the
            // preceding row. Preserve each candidate's relative screen Y.
            for (var i = topRow; i < Math.min(grid.count, topRow + 3 * columns); i++)
                appendAnchor(i)
            for (var j = Math.max(0, topRow - columns); j < topRow; j++)
                appendAnchor(j)
            return {anchors:anchors, row:topRow, offset:y - Math.floor(topRow / columns) * grid.cellHeight}
        }
        function rememberGridViewport(key) {
            if (!key || !imagePane.isTargetPane || !gridViewportReady)
                return
            viewportMemory[key] = captureGridViewport()
            var oldIndex = viewportMemoryKeys.indexOf(key)
            if (oldIndex >= 0)
                viewportMemoryKeys.splice(oldIndex, 1)
            viewportMemoryKeys.push(key)
            // Bound transient session history; a scope key is unique to the
            // HOST/stack session, so reloading another file cannot reuse it.
            if (viewportMemoryKeys.length > 1024)
                delete viewportMemory[viewportMemoryKeys.shift()]
        }
        function invalidateGridViewportRestore() {
            viewportRestoreEpoch += 1
            viewportRestorePending = false
            viewportEnsureToken = ""
            viewportEnsureScope = ""
            viewportEnsureEpoch = -1
            if (gridViewportReady) {
                viewportRestoreTimer.stop()
                viewportResizeTimer.stop()
            }
        }
        function beginManualViewportChange() {
            if (!imagePane.isTargetPane || !gridViewportReady)
                return
            // A wheel/page/drag/scrollbar gesture wins over a queued restore.
            invalidateGridViewportRestore()
            if (!viewportResetPending && controller.targetGridVisible &&
                viewportScopeKey === controller.gridScopeKey)
                viewportDisplayedScope = viewportScopeKey
        }
        function beginViewportModelReset() {
            if (!imagePane.isTargetPane || !gridViewportReady)
                return
            if (!viewportResetPending && viewportGridWasVisible && !viewportRestorePending &&
                viewportDisplayedScope === viewportScopeKey)
                rememberGridViewport(viewportScopeKey)
            viewportResetPending = true
            viewportDisplayedScope = ""
            invalidateGridViewportRestore()
        }
        function finishViewportModelReset() {
            if (!imagePane.isTargetPane || !gridViewportReady)
                return
            // Normally stateChanged follows the reset synchronously. Some
            // controller paths update the model directly; settle those too.
            viewportResetTimer.restart()
        }
        function syncGridViewportState() {
            if (!imagePane.isTargetPane || !gridViewportReady)
                return
            var key = controller.gridScopeKey
            var visibleNow = controller.targetGridVisible
            var changedScope = key !== viewportScopeKey
            var wasVisible = viewportGridWasVisible
            var reset = viewportResetPending
            // A hide or scope change with identical model rows may not reset
            // the model; capture the last valid visible viewport here as well.
            if (wasVisible && !reset && !viewportRestorePending &&
                viewportDisplayedScope === viewportScopeKey && (changedScope || !visibleNow))
                rememberGridViewport(viewportScopeKey)
            viewportScopeKey = key
            viewportGridWasVisible = visibleNow
            viewportResetPending = false
            if (!visibleNow || !key) {
                if (wasVisible || changedScope || reset)
                    invalidateGridViewportRestore()
                viewportDisplayedScope = ""
                return
            }
            if (changedScope || reset || !wasVisible) {
                viewportDisplayedScope = ""
                if (!viewportDragCommit)
                    queueGridViewportRestore("restore", "")
            }
        }
        function applyGridViewportAnchor(saved) {
            if (!saved || grid.count <= 0) {
                grid.positionViewAtBeginning()
                return
            }
            var row = -1
            var offset = saved.offset
            for (var i = 0; i < saved.anchors.length; i++) {
                row = controller.gridRowForToken(saved.anchors[i].token)
                if (row >= 0) {
                    offset = saved.anchors[i].offset
                    break
                }
            }
            if (row < 0)
                row = Math.min(saved.row, grid.count - 1)
            if (row >= 0) {
                grid.positionViewAtIndex(row, GridView.Beginning)
                grid.contentY = clampGridY(grid.contentY + offset)
            } else {
                grid.positionViewAtBeginning()
            }
        }
        function gridViewportCurrent(key, epoch) {
            return gridViewportReady && imagePane.isTargetPane && grid.visible &&
                controller.targetGridVisible && controller.gridScopeKey === key &&
                viewportScopeKey === key && viewportRestoreEpoch === epoch &&
                !viewportResetPending && !leftGestureArmed && !dragActive &&
                !grid.dragging && !grid.flicking && !gridScrollBar.pressed
        }
        function completeGridViewportPosition(key) {
            viewportRestorePending = false
            viewportDisplayedScope = key
            rememberGridViewport(key)
        }
        function setViewportEnsureTarget(key, epoch, token) {
            viewportEnsureScope = key
            viewportEnsureEpoch = epoch
            viewportEnsureToken = token || ""
        }
        function ensureViewportTokenVisible(token) {
            var row = controller.gridRowForToken(token)
            if (row < 0)
                return
            grid.positionViewAtIndex(row, GridView.Contain)
            grid.forceLayout()
            // Contain may have used the pre-polish viewport height, or leave
            // a partly visible cell unchanged. Finish against current geometry.
            var top = grid.originY + Math.floor(row / gridColumns()) * grid.cellHeight
            var bottom = top + Math.min(grid.cellHeight, grid.height)
            if (top < grid.contentY)
                grid.contentY = clampGridY(top)
            else if (bottom > grid.contentY + grid.height)
                grid.contentY = clampGridY(bottom - grid.height)
        }
        function correctViewportAfterResize() {
            // First restore the saved viewport; a simultaneous resize must
            // not overwrite that saved anchor before the restore consumes it.
            if (!viewportEnsureToken || viewportRestorePending)
                return
            viewportResizeTimer.scopeKey = viewportEnsureScope
            viewportResizeTimer.epoch = viewportEnsureEpoch
            viewportResizeTimer.token = viewportEnsureToken
            viewportResizeTimer.restart()
        }
        function runViewportCorrection(key, epoch, token) {
            if (viewportRestorePending || !gridViewportCurrent(key, epoch) || viewportEnsureToken !== token)
                return
            grid.forceLayout()
            ensureViewportTokenVisible(token)
            grid.forceLayout()
            completeGridViewportPosition(key)
        }
        function queueGridViewportRestore(reason, token) {
            if (!imagePane.isTargetPane || !gridViewportReady || !controller.targetGridVisible || !viewportScopeKey)
                return
            var key = viewportScopeKey
            var epoch = ++viewportRestoreEpoch
            viewportRestorePending = true
            setViewportEnsureTarget(key, epoch,
                (reason === "folder-up" || reason === "focus-return") ? token : "")
            viewportRestoreTimer.scopeKey = key
            viewportRestoreTimer.epoch = epoch
            viewportRestoreTimer.dragRequest = null
            viewportRestoreTimer.restart()
        }
        function runViewportRestore(key, epoch, dragRequest) {
            if (dragRequest) {
                restoreDragScroll(dragRequest.saved, dragRequest.host, dragRequest.folder,
                                  dragRequest.epoch, key, epoch)
                return
            }
            if (!gridViewportCurrent(key, epoch)) {
                if (viewportRestoreEpoch === epoch)
                    viewportRestorePending = false
                return
            }
            grid.forceLayout()
            applyGridViewportAnchor(viewportMemory[key])
            grid.forceLayout()
            // Folder-up restores the parent viewport but must show the
            // child just exited. Focus-return follows the actual viewed
            // file in its *current* sorted row, not its old index.
            if (viewportEnsureToken)
                ensureViewportTokenVisible(viewportEnsureToken)
            grid.forceLayout()
            completeGridViewportPosition(key)
            if (viewportEnsureToken)
                correctViewportAfterResize()
        }
        // Owned, single-shot timers cannot outlive this pane during engine
        // teardown (unlike a global Qt.callLater closure). Epoch and scope
        // checks still protect against rapid navigation and user scrolling.
        Timer {
            id: viewportResetTimer
            interval: 0
            repeat: false
            onTriggered: if (imagePane.viewportResetPending) imagePane.syncGridViewportState()
        }
        Timer {
            id: viewportRestoreTimer
            interval: 0
            repeat: false
            property string scopeKey: ""
            property int epoch: -1
            property var dragRequest: null
            onTriggered: imagePane.runViewportRestore(scopeKey, epoch, dragRequest)
        }
        Timer {
            id: viewportResizeTimer
            interval: 0
            repeat: false
            property string scopeKey: ""
            property int epoch: -1
            property string token: ""
            onTriggered: imagePane.runViewportCorrection(scopeKey, epoch, token)
        }
        Timer {
            id: dragCommitTimer
            interval: 0
            repeat: false
            property var request: null
            onTriggered: imagePane.commitDragRequest(request)
        }
        function requestedGridViewport(reason, token) {
            if (!imagePane.isTargetPane || !gridViewportReady)
                return
            syncGridViewportState()
            if (reason === "folder-enter" || reason === "folder-up" || reason === "focus-return")
                queueGridViewportRestore(reason, token)
        }
        // Stable cell geometry. Delegates provide visuals, never the active
        // gesture owner or the identity of the next insertion anchor.
        function gridCellAt(point) {
            var vp = root.contentItem.mapToItem(grid, point.x, point.y)
            if (vp.x < 0 || vp.y < 0 || vp.x >= grid.width || vp.y >= grid.height)
                return null
            var gp = root.contentItem.mapToItem(grid.contentItem, point.x, point.y)
            var gx = gp.x - grid.originX
            var gy = gp.y - grid.originY
            if (gx < 0 || gy < 0) return { blank:true }
            var columns = gridColumns()
            var column = Math.floor(gx / grid.cellWidth)
            var rowStart = Math.floor(gy / grid.cellHeight) * columns
            if (rowStart >= grid.count) return { blank:true }
            var row = rowStart + Math.min(column, columns-1)
            // Right-hand surplus space is the end of this row, never the
            // first cell of the next row. Empty bottom cells append.
            if (row >= grid.count) return { blank:true }
            var info = controller.gridRowSnapshot(row)
            if (!info.itemId) return null
            var x = gx - (row-rowStart)*grid.cellWidth
            var y = gy - Math.floor(gy/grid.cellHeight)*grid.cellHeight
            var width = grid.cellWidth-10
            var height = grid.cellHeight-10
            var inside = column < columns && x >= 0 && x < width && y >= 0 && y < height
            var check = inside && x >= width-29 && x < width-7 && y >= 7 && y < 29
            return { row:row, info:info, inside:inside, check:check,
                     after:column>=columns || x>width/2 || y>=height }
        }
        function resolveOrganizationDrop(point) {
            if (!dragSession || !controller.organizationDragValid(dragSession)) return null
            for (var i=0; i<crumbRepeater.count; i++) {
                var crumb=crumbRepeater.itemAt(i)
                if (!crumb) continue
                var p=root.contentItem.mapToItem(crumb,point.x,point.y)
                var visiblePoint=root.contentItem.mapToItem(crumbs,point.x,point.y)
                if (visiblePoint.x>=0 && visiblePoint.x<crumbs.width && visiblePoint.y>=0 && visiblePoint.y<crumbs.height &&
                    p.x>=0 && p.y>=0 && p.x<crumb.width && p.y<crumb.height) {
                    var r=controller.previewOrganizationDrop(dragSession,crumb.modelData.id,false,true)
                    if (!r || r.into!==true) return null
                    r.crumb=true
                    return r
                }
            }
            var hit=gridCellAt(point)
            if (!hit) return null
            if (hit.blank) {
                var blank=controller.previewOrganizationDrop(dragSession,"",true,false)
                return blank && blank.lineCard ? blank : null
            }
            var into=hit.info.sourceKind==="folder" && hit.inside
            var result=controller.previewOrganizationDrop(dragSession,hit.info.itemId,hit.after,into)
            return result && (result.into || result.lineCard) ? result : null
        }
        function updateOrganizationDrag(point) {
            dragPoint=point
            if (dragActive)
                organizationDrop=resolveOrganizationDrop(point)
        }
        function startOrganizationDrag() {
            if (!leftGestureArmed || !dragSession || !controller.organizationDragValid(dragSession)) return
            dragActive=true
            draggedName=leftPress.name
            organizationDrop=resolveOrganizationDrop(dragPoint)
        }
        function cancelOrganizationDrag() {
            leftGestureEpoch += 1
            leftGestureArmed=false
            dragActive=false
            leftMoved=false
            leftPress=null
            dragSession=null
            organizationDrop=null
        }
        function captureDragScroll(session, result) {
            var columns=gridColumns()
            var topRow=Math.max(0,Math.floor((grid.contentY-grid.originY)/grid.cellHeight)*columns)
            var offset=grid.contentY-grid.originY-Math.floor(topRow/columns)*grid.cellHeight
            var anchor=""
            // Keep the first surviving near-top card at its screen location.
            for (var row=topRow; row<Math.min(grid.count,topRow+columns); row++) {
                var info=controller.gridRowSnapshot(row)
                if (info.itemId && session.items.indexOf(info.itemId)<0) { anchor=info.itemId; break }
            }
            return {anchor:anchor, fallback:result.lineCard || result.target || "", row:topRow, offset:offset}
        }
        function restoreDragScroll(saved, host, folder, epoch, key, viewportEpoch) {
            if (!imagePane.organizedGrid || root.passwordHost!==host || controller.currentFolderId!==folder ||
                leftGestureArmed || leftGestureEpoch!==epoch || !gridViewportCurrent(key, viewportEpoch)) {
                if (viewportRestoreEpoch === viewportEpoch)
                    viewportRestorePending = false
                return
            }
            grid.forceLayout()
            var row=controller.gridRowForToken(saved.anchor)
            if (row<0) row=controller.gridRowForToken(saved.fallback)
            if (row<0) row=Math.min(saved.row,grid.count-1)
            if (row>=0) {
                grid.positionViewAtIndex(row,GridView.Beginning)
                grid.contentY=imagePane.clampGridY(grid.contentY+saved.offset)
                grid.forceLayout()
            }
            completeGridViewportPosition(key)
        }
        function finishOrganizationDrag(point) {
            // Resolve once more against current geometry, not an old wheel marker.
            var result=resolveOrganizationDrop(point)
            var session=dragSession
            var host=root.passwordHost
            var folder=controller.currentFolderId
            var key=controller.gridScopeKey
            var saved=result ? captureDragScroll(session,result) : null
            cancelOrganizationDrag()
            if (!result) return
            dragCommitTimer.request = {session:session, result:result, host:host, folder:folder,
                key:key, saved:saved, commitEpoch:leftGestureEpoch, viewEpoch:root.gridContextEpoch}
            dragCommitTimer.restart()
        }
        function commitDragRequest(request) {
            if (!request || root.passwordHost!==request.host || controller.currentFolderId!==request.folder ||
                controller.gridScopeKey!==request.key || root.gridContextEpoch!==request.viewEpoch ||
                leftGestureEpoch!==request.commitEpoch || leftGestureArmed || !root.contextInputScopeActive) return
            // A drag already has a more suitable near-top anchor excluding
            // the moved items. Suppress the generic reset recovery.
            invalidateGridViewportRestore()
            viewportDragCommit = true
            var changed = false
            try {
                changed=controller.commitOrganizationDrag(request.session,request.result.anchor,
                    request.result.anchorAfter===true,request.result.into)
                syncGridViewportState()
            } finally {
                viewportDragCommit = false
            }
            if (changed) {
                var viewportEpoch=++viewportRestoreEpoch
                viewportRestorePending=true
                viewportRestoreTimer.scopeKey=request.key
                viewportRestoreTimer.epoch=viewportEpoch
                viewportRestoreTimer.dragRequest={saved:request.saved, host:request.host,
                    folder:request.folder, epoch:leftGestureEpoch}
                viewportRestoreTimer.restart()
            }
        }
        function activateGridClick(info, check, modifiers) {
            if (check) {
                if (info.sourceKind==="folder") controller.toggleFolderSelection(info.itemId)
                else controller.toggleTargetSelection(info.itemIndex)
            } else if (info.sourceKind==="folder") {
                if (modifiers & Qt.ControlModifier) controller.toggleFolderSelection(info.itemId)
                else controller.openFolder(info.itemId)
            } else if (modifiers & Qt.ShiftModifier)
                controller.selectTargetRange(info.itemIndex,Boolean(modifiers & Qt.ControlModifier))
            else if (modifiers & Qt.ControlModifier)
                controller.toggleTargetSelection(info.itemIndex)
            else if (imagePane.capsuleMode && info.unlocked && !info.revealed) {
                controller.prepareContextTarget(info.itemIndex)
                controller.revealCapsuleAt(info.itemIndex)
            } else controller.focusTarget(info.itemIndex)
        }
        onOrganizedGridChanged: if (!organizedGrid) cancelOrganizationDrag()
        Connections {
            target: imagePane.isTargetPane ? controller.targetModel : null
            function onModelAboutToBeReset() {
                imagePane.beginViewportModelReset()
                if (imagePane.organizedGrid || imagePane.dragActive || imagePane.leftGestureArmed)
                    imagePane.cancelOrganizationDrag()
            }
            function onModelReset() { imagePane.finishViewportModelReset() }
        }
        Connections {
            target: controller
            function onStateChanged() {
                if (imagePane.dragSession && !controller.organizationDragValid(imagePane.dragSession))
                    imagePane.cancelOrganizationDrag()
                imagePane.syncGridViewportState()
            }
            function onGridViewportRequested(reason, token) { imagePane.requestedGridViewport(reason, token) }
        }
        Connections {
            target: root
            function onActiveChanged() { if (!root.active) imagePane.cancelOrganizationDrag() }
            function onPasswordHostChanged() { imagePane.cancelOrganizationDrag() }
            function onContextInputScopeActiveChanged() {
                if (!root.contextInputScopeActive) imagePane.cancelOrganizationDrag()
            }
        }
        Shortcut {
            sequence: "Escape"
            enabled: imagePane.leftGestureArmed
            onActivated: imagePane.cancelOrganizationDrag()
        }
        Rectangle {
            parent: root.contentItem
            x: imagePane.dragPoint.x+8; y: imagePane.dragPoint.y+8
            width: 132; height: 34; radius: 5; z: 10000
            objectName: imagePane.isTargetPane ? "organizationDragGhost" : "hostDragGhost"
            visible: imagePane.dragActive
            color: root.panelRaised; border.color: root.selectionColor
            Label { anchors.centerIn: parent; width:parent.width-8; elide:Text.ElideRight; horizontalAlignment:Text.AlignHCenter; text: imagePane.draggedName; color:root.textColor }
        }
        function contextHit(source, mx, my) {
            var vp = source.mapToItem(grid, mx, my)
            if (vp.x < 0 || vp.y < 0 || vp.x >= grid.width || vp.y >= grid.height)
                return null
            var gp = source.mapToItem(grid.contentItem, mx, my)
            var row = grid.indexAt(gp.x, gp.y)
            if (row < 0)
                return { kind: "blank", id: "" }
            var candidate = grid.itemAtIndex(row)
            if (!candidate)
                return null
            var local = source.mapToItem(candidate, mx, my)
            if (local.x < 0 || local.y < 0 || local.x >= candidate.width || local.y >= candidate.height)
                return { kind: "blank", id: "" }
            return { kind: "card", id: candidate.itemId, card: candidate }
        }
        function scrollGridPage(direction) {
            if (!grid.visible)
                return
            beginManualViewportChange()
            grid.contentY = clampGridY(grid.contentY + direction * Math.max(80, grid.height * 0.82))
        }
        function presentGridReveal(index, effect) {
            if (!grid.visible)
                return
            var row = controller.rowForCapsule(index)
            if (row < 0)
                return
            // Explicit gradual reveal presentation wins over any recovery
            // queued by the model/folder reset earlier in this same update.
            syncGridViewportState()
            invalidateGridViewportRestore()
            // Folder changes reset the model and create new delegates. Lay out
            // the new folder before locating the revealed card. Its first token
            // may already be set when the delegate is constructed.
            grid.forceLayout()
            grid.currentIndex = row
            var token = controller.gridRowSnapshot(row).itemId
            if (token) {
                setViewportEnsureTarget(viewportScopeKey, viewportRestoreEpoch, token)
                ensureViewportTokenVisible(token)
            } else {
                grid.positionViewAtIndex(row, GridView.Contain)
            }
            grid.forceLayout()
            completeGridViewportPosition(viewportScopeKey)
            if (token)
                correctViewportAfterResize()
            var card = grid.itemAtIndex(row)
            if (card && card.itemIndex === index)
                card.playRevealPresentation(effect)
        }
        onSelectionCountChanged: syncPasswordScope()
        onHasCurrentPendingFileChanged: syncPasswordScope()
        onPendingFolderCheckedChanged: syncPasswordScope()
        onNarrowHeaderChanged: syncPasswordScope()
        onPendingEncryptionChanged: syncPasswordScope()
        onGridVisibleChanged: {
            syncPasswordScope()
            syncGridViewportState()
        }
        Component.onCompleted: {
            passwordScopeReady = true
            syncPasswordScope()
            gridViewportReady = true
            syncGridViewportState()
        }

        ListModel {
            id: passwordScopeModel
            ListElement { text: "This"; value: "current"; scopeAllowed: false }
            ListElement { text: "Selected (0)"; value: "selection"; scopeAllowed: false }
            ListElement { text: "Unset"; value: "unassigned"; scopeAllowed: true }
            ListElement { text: "All"; value: "all"; scopeAllowed: true }
        }
        Timer {
            id: passwordScopeSync
            interval: 0
            repeat: false
            onTriggered: {
                if (!imagePane.pendingEncryption)
                    return
                if (imagePane.gridVisible && imagePane.selectionCount > 0 &&
                    (imagePane.selectionCount > 1 || imagePane.pendingFolderChecked || !imagePane.hasCurrentPendingFile)) {
                    passwordScope.currentIndex = 1
                    imagePane.passwordScopeValue = "selection"
                } else if ((imagePane.selectionCount < 2 && imagePane.passwordScopeValue === "selection") ||
                           imagePane.passwordScopeValue === "" ||
                           (imagePane.passwordScopeValue === "current" && !imagePane.hasCurrentPendingFile)) {
                    if (imagePane.hasCurrentPendingFile) {
                        passwordScope.currentIndex = 0
                        imagePane.passwordScopeValue = "current"
                    } else {
                        // Never silently switch to a scope that would change files
                        // outside the visible empty/current pending folder.
                        passwordScope.currentIndex = -1
                        imagePane.passwordScopeValue = ""
                    }
                }
            }
        }

        color: root.panelColor
        radius: 10
        border.color: root.lineColor
        clip: true

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 1
            spacing: 0
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 58
                color: "#202631"
                radius: 9
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 15
                    anchors.rightMargin: 9
                    spacing: 5
                    ColumnLayout {
                        visible: !imagePane.narrowHeader
                        Layout.fillWidth: true
                        Layout.minimumWidth: 72
                        spacing: 0
                        Label { Layout.fillWidth: true; text: imagePane.paneTitle; color: root.textColor; font.pixelSize: 12; font.weight: Font.DemiBold; elide: Text.ElideMiddle }
                        Label { Layout.fillWidth: true; text: imagePane.details; color: root.mutedColor; font.pixelSize: 9; elide: Text.ElideRight }
                    }
                    TextField {
                        id: inlinePassword
                        visible: imagePane.isTargetPane && (imagePane.pendingEncryption || imagePane.capsuleMode)
                        enabled: (imagePane.pendingEncryption && imagePane.scopeAvailable && !controller.operationActive) ||
                            (imagePane.capsuleMode && controller.lockedCapsuleCount > 0 && !controller.operationActive)
                        Layout.minimumWidth: 64
                        Layout.preferredWidth: imagePane.narrowHeader ? 94 : 125
                        placeholderText: imagePane.pendingEncryption ? "Password" : (controller.lockedCapsuleCount > 0 ? "Password" : "All Unlocked")
                        objectName: imagePane.isTargetPane ? "unifiedTargetPassword" : "hostPassword"
                        text: imagePane.capsuleMode ? root.unifiedPasswordDraft : ""
                        onTextEdited: if (imagePane.capsuleMode) root.unifiedPasswordDraft = text
                        onEnabledChanged: if (!enabled && imagePane.capsuleMode) root.unifiedPasswordDraft = ""
                        echoMode: TextInput.Password
                        passwordMaskDelay: 0
                        font.pixelSize: 9
                        onAccepted: {
                            if (imagePane.capsuleMode) {
                                imagePane.unlockRequested(text)
                                clear()
                            } else if (inlineConfirmation.text.length > 0) {
                                imagePane.passwordAssignmentRequested(inlinePassword.text, inlineConfirmation.text, imagePane.passwordScopeValue)
                                inlinePassword.clear(); inlineConfirmation.clear()
                            } else
                                inlineConfirmation.forceActiveFocus()
                        }
                    }
                    TextField {
                        id: inlineConfirmation
                        objectName: imagePane.isTargetPane ? "targetPasswordConfirmation" : "hostPasswordConfirmation"
                        visible: imagePane.isTargetPane && imagePane.pendingEncryption
                        enabled: imagePane.scopeAvailable && !controller.operationActive
                        Layout.minimumWidth: 54
                        Layout.preferredWidth: imagePane.narrowHeader ? 62 : 86
                        placeholderText: "Repeat"
                        echoMode: TextInput.Password
                        passwordMaskDelay: 0
                        font.pixelSize: 9
                        onAccepted: {
                            imagePane.passwordAssignmentRequested(inlinePassword.text, text, imagePane.passwordScopeValue)
                            inlinePassword.clear(); clear()
                        }
                    }
                    ComboBox {
                        id: passwordScope
                        objectName: imagePane.isTargetPane ? "targetPasswordScope" : "hostPasswordScope"
                        visible: imagePane.isTargetPane && imagePane.pendingEncryption
                        enabled: !controller.operationActive
                        Layout.minimumWidth: 62
                        Layout.preferredWidth: imagePane.narrowHeader ? 70 : 92
                        textRole: "text"
                        valueRole: "value"
                        model: passwordScopeModel
                        font.pixelSize: 9
                        displayText: currentIndex < 0 ? "Scope" : currentText
                        delegate: ItemDelegate {
                            width: passwordScope.width
                            text: model.text
                            enabled: model.scopeAllowed
                            highlighted: passwordScope.highlightedIndex === index
                            font.pixelSize: passwordScope.font.pixelSize
                        }
                        onActivated: {
                            if (currentIndex >= 0 && passwordScopeModel.get(currentIndex).scopeAllowed)
                                imagePane.passwordScopeValue = passwordScopeModel.get(currentIndex).value
                            else
                                imagePane.syncPasswordScope()
                        }
                    }
                    TargetActionButton {
                        visible: imagePane.isTargetPane && imagePane.pendingEncryption
                        objectName: imagePane.isTargetPane ? "targetPasswordSetButton" : "hostPasswordSetButton"
                        enabled: imagePane.scopeAvailable && !controller.operationActive
                        iconText: "✓"; fullText: "Set"; compactText: "Set"; minimalText: "S"; operationName: "Set password using the selected scope"; textTier: imagePane.actionTextTier
                        onClicked: {
                            imagePane.passwordAssignmentRequested(inlinePassword.text, inlineConfirmation.text, imagePane.passwordScopeValue)
                            inlinePassword.clear(); inlineConfirmation.clear()
                        }
                    }
                    TargetActionButton { visible: imagePane.isTargetPane && imagePane.pendingEncryption && imagePane.passwordAssigned && imagePane.hasCurrentPendingFile; enabled: !controller.operationActive; iconText: "⌫"; fullText: "Unset"; compactText: "Unset"; minimalText: "U"; operationName: "Clear this target's password assignment"; textTier: imagePane.actionTextTier; onClicked: imagePane.passwordClearRequested() }
                    TargetActionButton {
                        visible: imagePane.isTargetPane && imagePane.capsuleMode
                        iconText: "🔒"; fullText: "Lock"; compactText: "Lock"; minimalText: "L"
                        textTier: imagePane.actionTextTier
                        operationName: "Forget every protected session key represented in selection"
                        enabled: controller.actionUnlockedCount > 0 && !controller.operationActive
                        onClicked: root.requestLockSelection()
                    }
                    TargetActionButton {
                        objectName: imagePane.isTargetPane ? "targetRevealSelectionButton" : "hostRevealSelectionButton"
                        visible: imagePane.isTargetPane && imagePane.capsuleMode
                        iconText: imagePane.selectedAllRevealed ? "◌" : "◉"
                        fullText: imagePane.selectedAllRevealed ? "Hide" : "Reveal"
                        compactText: imagePane.selectedAllRevealed ? "Hide" : "Rev"
                        minimalText: imagePane.selectedAllRevealed ? "H" : "V"
                        operationName: imagePane.selectedAllRevealed
                            ? "Hide the selected verified session copies"
                            : (!controller.settings.gradual_reveal && controller.settings.focused_revealing
                                ? root.focusedRevealOperationName(controller.settings.focused_reveal_interval_ms)
                                : "Decode and reveal the selected unlocked capsules")
                        textTier: imagePane.actionTextTier
                        enabled: !controller.operationActive && imagePane.selectionCount > 0
                        onClicked: imagePane.revealRequested()
                    }
                    TargetActionButton { objectName: imagePane.isTargetPane ? "previousFocusedTargetButton" : "previousFocusedHostButton"; visible: imagePane.navigationVisible; enabled: controller.targetNavigationAllowed; forceIcon: true; iconText: "‹"; operationName: "Previous target (Left arrow)"; onClicked: imagePane.previousRequested() }
                    Label { visible: imagePane.navigationVisible; text: imagePane.positionText; color: root.mutedColor; font.pixelSize: 9 }
                    TargetActionButton { objectName: imagePane.isTargetPane ? "nextFocusedTargetButton" : "nextFocusedHostButton"; visible: imagePane.navigationVisible; enabled: controller.targetNavigationAllowed; forceIcon: true; iconText: "›"; operationName: "Next target (Right arrow)"; onClicked: imagePane.nextRequested() }
                    TargetActionButton { objectName: imagePane.isTargetPane ? "targetReturnGridButton" : "hostReturnGridButton"; visible: (imagePane.itemCount > 1 || imagePane.capsuleMode || imagePane.pendingTreeMode) && !imagePane.gridVisible; iconText: "▦"; fullText: "Grid"; compactText: "Grid"; minimalText: "G"; operationName: "Return to Grid"; textTier: imagePane.actionTextTier; onClicked: imagePane.gridRequested() }
                    TargetActionButton { visible: imagePane.allowFocus && imagePane.imageSource.length > 0 && !imagePane.gridVisible; iconText: "⛶"; fullText: "Focus"; compactText: "Focus"; minimalText: "F"; operationName: "Open internally"; textTier: imagePane.actionTextTier; onClicked: imagePane.focusRequested() }
                    TargetActionButton { visible: imagePane.capsuleMode; iconText: "⇩"; fullText: "Extract"; compactText: "Ext"; minimalText: "E"; operationName: imagePane.selectionCount > 1 ? "Extract selected targets (" + imagePane.selectionCount + ")" : "Extract selected target"; textTier: imagePane.actionTextTier; enabled: imagePane.selectionCount > 0 && !controller.busy; onClicked: imagePane.extractRequested() }
                    TargetActionButton { visible: imagePane.capsuleMode; iconText: "⊖"; fullText: "Remove"; compactText: "Rem"; minimalText: "R"; operationName: imagePane.selectionCount > 1 ? "Remove selected targets (" + imagePane.selectionCount + ")" : "Remove selected target"; textTier: imagePane.actionTextTier; enabled: imagePane.selectionCount > 0 && controller.hostWritable && !controller.operationActive; onClicked: imagePane.removeRequested() }
                    TargetActionButton {
                        id: revealAllHeaderButton
                        visible: imagePane.revealAllVisible
                        forceIcon: true
                        iconText: imagePane.revealAllRunning ? "◌" : "◉"
                        fullText: imagePane.revealAllRunning ? "Interrupt" : "Reveal All"
                        compactText: imagePane.revealAllRunning ? "Stop" : "All"
                        minimalText: imagePane.revealAllRunning ? "S" : "A"
                        operationName: imagePane.revealAllRunning
                            ? "Interrupt the running reveal sequence"
                            : "Reveal every currently unlocked capsule"
                        textTier: imagePane.actionTextTier
                        enabled: imagePane.revealAllRunning || (controller.unrevealedUnlockedCapsuleCount > 0 && !controller.busy)
                        onClicked: imagePane.revealAllRequested()
                        RotationAnimator {
                            target: revealAllHeaderButton.contentItem
                            from: 0; to: 360; duration: 900
                            loops: Animation.Infinite
                            running: imagePane.revealAllRunning && revealAllHeaderButton.iconMode
                        }
                    }
                    TargetActionButton { visible: imagePane.revealAllVisible; forceIcon: true; iconText: "◌"; fullText: "Hide All"; operationName: "Hide every currently revealed capsule"; enabled: controller.revealedCapsuleCount > 0 && !controller.operationActive; onClicked: controller.hideAllCapsules() }
                    TargetActionButton { visible: imagePane.revealAllVisible; forceIcon: true; iconText: "🔒"; fullText: "Lock All"; operationName: "Lock every currently unlocked protected capsule"; enabled: controller.protectedUnlockedCount > 0 && !controller.operationActive; onClicked: controller.lockAllCapsules() }
                    TargetActionButton {
                        objectName: imagePane.isTargetPane ? "clearPendingTargetButton" : "clearHostButton"
                        visible: imagePane.itemCount > 0 && (!imagePane.isTargetPane || !imagePane.capsuleMode)
                        enabled: !imagePane.pendingTreeMode || (!controller.operationActive &&
                                 (imagePane.pendingSelection || imagePane.hasCurrentPendingFile))
                        forceIcon: !imagePane.isTargetPane
                        iconText: "×"; fullText: "Clear"; compactText: "Clear"; minimalText: "C"
                        operationName: imagePane.isTargetPane
                            ? (imagePane.pendingTreeMode && imagePane.pendingSelection ? "Remove checked pending files and folders from staging" : "Remove the current pending target")
                            : "Clear host and stop inspection"
                        textTier: imagePane.actionTextTier
                        onClicked: imagePane.clearRequested()
                    }
                    TargetActionButton {
                        objectName: imagePane.isTargetPane ? "clearAllPendingTargetsButton" : "clearAllHostButton"
                        visible: imagePane.isTargetPane && !imagePane.capsuleMode && (imagePane.itemCount > 1 || imagePane.pendingTreeMode)
                        enabled: !controller.operationActive
                        iconText: "⊠"; fullText: "Clear All"; compactText: "All"; minimalText: "A"; operationName: "Remove all pending files and folders from staging"; textTier: imagePane.actionTextTier
                        onClicked: imagePane.clearAllRequested()
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: 32
                visible: imagePane.isTargetPane && imagePane.gridVisible && (controller.organizationReady || imagePane.pendingTreeMode)
                spacing: 4
                Button { visible: controller.organizationReady; text: "+"; enabled: controller.layoutEditable; ToolTip.visible: hovered; ToolTip.text: "New folder"; onClicked: { folderNameDialog.token = ""; folderNameField.clear(); folderNameDialog.open() } }
                Flickable {
                    id: crumbs
                    Layout.fillWidth: true; Layout.preferredHeight: 30
                    clip: true; contentWidth: crumbRow.width; contentHeight: 30
                    Row {
                        id: crumbRow
                        spacing: 3
                        Repeater {
                            id: crumbRepeater
                            model: controller.folderBreadcrumbs
                            delegate: Button {
                                required property var modelData
                                objectName: (imagePane.isTargetPane ? "breadcrumb-" : "host-breadcrumb-") + modelData.id
                                height: 28
                                text: modelData.name + " ›"
                                onClicked: controller.openFolder(modelData.id)
                                background: Rectangle { radius: 4; color: root.panelRaised; border.color: imagePane.organizationDrop && imagePane.organizationDrop.crumb && imagePane.organizationDrop.target===modelData.id ? root.selectionColor : root.lineColor; border.width: imagePane.organizationDrop && imagePane.organizationDrop.crumb && imagePane.organizationDrop.target===modelData.id ? 2 : 1 }
                            }
                        }
                    }
                }
                ComboBox {
                    id: gridSortBox
                    objectName: imagePane.isTargetPane ? "targetLayoutSortBox" : "hostLayoutSortBox"
                    visible: controller.organizationReady
                    enabled: controller.layoutEditable
                    Layout.preferredWidth: 105
                    model: ["Manual", "Name", "Type", "Size", "Lock state"]
                    currentIndex: ["manual","name","type","size","lock"].indexOf(controller.gridSort)
                    onActivated: controller.setGridSort(["manual","name","type","size","lock"][currentIndex])
                }
                ToolButton { visible: controller.organizationReady; text: "↶"; enabled: controller.canUndoLayout && controller.layoutEditable; onClicked: controller.layoutHistory(false); ToolTip.visible: hovered; ToolTip.text: "Undo organization" }
                ToolButton { visible: controller.organizationReady; text: "↷"; enabled: controller.canRedoLayout && controller.layoutEditable; onClicked: controller.layoutHistory(true); ToolTip.visible: hovered; ToolTip.text: "Redo organization" }
            }
            Item {
                id: viewport
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                Rectangle { anchors.fill: parent; color: root.scheme.background || "#11151b" }
                Image {
                    id: panePreview
                    anchors.fill: parent
                    anchors.margins: 12
                    source: (imagePane.assetKind === "image" || imagePane.assetKind === "video") && !imagePane.gridVisible ? imagePane.previewSource : ""
                    fillMode: Image.PreserveAspectFit
                    asynchronous: true
                    cache: false
                    smooth: true
                    mipmap: true
                    opacity: imagePane.contentOpacity
                    scale: imagePane.zoom
                    visible: (imagePane.assetKind === "image" || imagePane.assetKind === "video") && !imagePane.gridVisible && source.toString().length > 0
                }
                Rectangle {
                    anchors.centerIn: parent
                    width: 58; height: 58; radius: 29
                    visible: imagePane.assetKind === "video" && !imagePane.gridVisible && imagePane.previewSource.length > 0
                    color: "#c91a2029"; border.color: root.accentColor
                    Label { anchors.centerIn: parent; text: "▶"; color: root.textColor; font.pixelSize: 25 }
                    MouseArea { anchors.fill: parent; onClicked: imagePane.focusRequested() }
                }
                Column {
                    anchors.centerIn: parent
                    spacing: 8
                    visible: imagePane.isTargetPane && imagePane.assetKind === "image" && panePreview.status === Image.Error
                    Label { text: "Preview unavailable for this image"; color: root.mutedColor }
                    Button { text: "Open externally"; onClicked: controller.openCurrentExternal(); ToolTip.visible: hovered; ToolTip.text: "Try the system's default image application" }
                }
                // One right-button press owner spans both Focused and Grid modes.
                // Neither the grid nor its delegates observe this composed click.
                // Snapshot the initial mode and hit, and act only on a matching
                // release. A delayed release/context-menu notification without a
                // fresh Grid press cannot open a menu. Switch modes after dispatch.
                MouseArea {
                    id: targetRightGesture
                    objectName: imagePane.isTargetPane ? "targetRightGesture" : "hostRightGesture"
                    anchors.fill: parent
                    z: 130
                    enabled: imagePane.isTargetPane && (imagePane.itemCount > 1 || imagePane.capsuleMode || imagePane.pendingTreeMode)
                    acceptedButtons: Qt.RightButton
                    preventStealing: true
                    propagateComposedEvents: false
                    property string pressMode: ""
                    property string pressKind: ""
                    property string pressId: ""
                    property string pressFolder: ""
                    property string pressHost: ""
                    property int pressEpoch: -1
                    property point pressPosition: Qt.point(0,0)
                    property bool movedAway: false
                    function resetGesture() {
                        pressMode = ""
                        pressKind = ""
                        pressId = ""
                        pressEpoch = -1
                        movedAway = false
                    }
                    function exceedsClickDistance(mx, my) {
                        return Math.abs(mx - pressPosition.x) > 8 || Math.abs(my - pressPosition.y) > 8
                    }
                    onPressed: function(mouse) {
                        resetGesture()
                        mouse.accepted = true
                        // Only the fresh physical press can arm a mode.
                        pressPosition = Qt.point(mouse.x, mouse.y)
                        if (imagePane.dragActive || imagePane.leftGestureArmed)
                            return
                        pressMode = imagePane.gridVisible ? "grid" : "focused"
                        if (pressMode === "grid" && controller.contextGuard.isBlocked()) {
                            resetGesture()
                            return
                        }
                        pressEpoch = root.gridContextEpoch
                        pressHost = root.passwordHost
                        if (pressMode === "focused")
                            root.focusRightOwner = "inline"
                        if (pressMode === "grid") {
                            imagePane.beginManualViewportChange()
                            var hit = imagePane.contextHit(targetRightGesture, mouse.x, mouse.y)
                            if (!hit) {
                                resetGesture()
                                return
                            }
                            pressKind = hit.kind
                            pressId = hit.id
                            pressFolder = controller.currentFolderId
                        }
                    }
                    onPositionChanged: function(mouse) {
                        if (pressMode && exceedsClickDistance(mouse.x, mouse.y))
                            movedAway = true
                    }
                    onReleased: function(mouse) {
                        mouse.accepted = true
                        var mode = pressMode
                        var kind = pressKind
                        var id = pressId
                        var folder = pressFolder
                        var epoch = pressEpoch
                        var host = pressHost
                        var isClick = !movedAway && !exceedsClickDistance(mouse.x, mouse.y)
                        resetGesture()
                        if (mode === "focused") {
                            if (isClick && !imagePane.gridVisible && host === root.passwordHost) {
                                var returnEpoch = root.beginRightReturn()
                                Qt.callLater(function() {
                                    // Start the configured cooldown at actual exposure,
                                    // not at the initiating press or queued release.
                                    try {
                                        if (!imagePane.gridVisible && host === root.passwordHost &&
                                            returnEpoch === root.gridContextEpoch)
                                            controller.showTargetGrid()
                                    } finally { root.commitRightReturn() }
                                })
                            } else if (imagePane.gridVisible)
                                root.retireFocusRight("inline")
                            else if (root.focusRightOwner === "inline")
                                root.focusRightOwner = ""
                            return
                        }
                        if (!mode || !isClick || !root.canOpenGridContext(epoch, host) ||
                            controller.currentFolderId !== folder)
                            return
                        var mx = mouse.x
                        var my = mouse.y
                        var hit = imagePane.contextHit(targetRightGesture, mx, my)
                        if (!hit || hit.kind !== kind || hit.id !== id)
                            return
                        // Do not open a new Popup while the originating release
                        // is still being dispatched. Recheck hit and folder.
                        Qt.callLater(function() {
                            if (!root.canOpenGridContext(epoch, host) || controller.currentFolderId !== folder)
                                return
                            var currentHit = imagePane.contextHit(targetRightGesture, mx, my)
                            if (!currentHit || currentHit.kind !== kind || currentHit.id !== id)
                                return
                            if (currentHit.kind === "card")
                                currentHit.card.openGridContext(epoch, host)
                            else if (controller.organizationReady)
                                root.showGridContextMenu(blankGridMenu, epoch, host)
                        })
                    }
                    onCanceled: {
                        if (pressMode === "focused")
                            root.retireFocusRight("inline")
                        resetGesture()
                    }
                    onEnabledChanged: if (!enabled) {
                        if (pressMode === "focused")
                            root.retireFocusRight("inline")
                        resetGesture()
                    }
                }
                TapHandler {
                    enabled: imagePane.isTargetPane && !imagePane.gridVisible
                        && controller.revealCountdownRemainingMs > 0
                    acceptedButtons: Qt.LeftButton
                    onTapped: controller.interruptFocusedReveal()
                }
                Rectangle {
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.bottom: parent.bottom
                    anchors.bottomMargin: 18
                    width: Math.min(parent.width - 36, 350)
                    height: 34
                    radius: 17
                    z: 120
                    visible: imagePane.isTargetPane && !imagePane.gridVisible
                        && controller.revealCountdownRemainingMs > 0
                    color: "#dd18202a"
                    border.color: root.accentColor
                    Label {
                        anchors.centerIn: parent
                        text: "Next in " + (controller.revealCountdownRemainingMs / 1000).toFixed(1)
                            + " s · click image to stop"
                        color: root.textColor
                        font.pixelSize: 10
                    }
                }
                // This MouseArea lives in the viewport, not a virtualized
                // delegate. It owns the entire left gesture from press to release.
                MouseArea {
                    id: stableGridGesture
                    objectName: imagePane.isTargetPane ? "targetStableGridGesture" : "hostStableGridGesture"
                    anchors.fill: grid
                    z: 110
                    enabled: imagePane.organizedGrid
                    acceptedButtons: Qt.LeftButton
                    preventStealing: true
                    propagateComposedEvents: false
                    function scenePoint(mouse) { return mapToItem(root.contentItem,mouse.x,mouse.y) }
                    onPressed: function(mouse) {
                        imagePane.beginManualViewportChange()
                        imagePane.cancelOrganizationDrag()
                        var point=scenePoint(mouse)
                        var bar=stableGridGesture.mapToItem(gridScrollBar,mouse.x,mouse.y)
                        if (gridScrollBar.visible && gridScrollBar.size<1 &&
                            bar.x>=0 && bar.x<gridScrollBar.width && bar.y>=0 && bar.y<gridScrollBar.height) {
                            mouse.accepted=false
                            return
                        }
                        var hit=imagePane.gridCellAt(point)
                        if (!hit || hit.blank || !hit.inside) {
                            mouse.accepted=false
                            return
                        }
                        mouse.accepted=true
                        imagePane.leftGestureArmed=true
                        imagePane.leftPress=hit.info
                        imagePane.leftPress.check=hit.check
                        imagePane.leftPress.modifiers=mouse.modifiers
                        imagePane.leftPressPoint=point
                        imagePane.dragPoint=point
                        if (!hit.check && controller.layoutEditable) {
                            var session=controller.beginOrganizationDrag(hit.info.itemId)
                            imagePane.dragSession=session.source ? session : null
                        }
                    }
                    onPositionChanged: function(mouse) {
                        if (!imagePane.leftGestureArmed) return
                        var point=scenePoint(mouse)
                        if (Math.abs(point.x-imagePane.leftPressPoint.x)>8 ||
                            Math.abs(point.y-imagePane.leftPressPoint.y)>8) {
                            imagePane.leftMoved=true
                            imagePane.dragPoint=point
                            if (!imagePane.dragActive)
                                imagePane.startOrganizationDrag()
                        }
                        imagePane.updateOrganizationDrag(point)
                    }
                    onReleased: function(mouse) {
                        if (!imagePane.leftGestureArmed) return
                        mouse.accepted=true
                        var point=scenePoint(mouse)
                        if (imagePane.dragActive) {
                            imagePane.finishOrganizationDrag(point)
                            return
                        }
                        var press=imagePane.leftPress
                        var hit=imagePane.gridCellAt(point)
                        var click=!imagePane.leftMoved && hit && hit.inside &&
                            hit.info.itemId===press.itemId && hit.check===press.check &&
                            Math.abs(point.x-imagePane.leftPressPoint.x)<=8 &&
                            Math.abs(point.y-imagePane.leftPressPoint.y)<=8
                        imagePane.cancelOrganizationDrag()
                        if (click) imagePane.activateGridClick(hit.info,press.check,press.modifiers)
                    }
                    onCanceled: imagePane.cancelOrganizationDrag()
                    onEnabledChanged: if (!enabled) imagePane.cancelOrganizationDrag()
                }
                GridView {
                    id: grid
                    objectName: imagePane.isTargetPane ? "targetGrid" : "hostGrid"
                    anchors.fill: parent
                    anchors.margins: 12
                    visible: imagePane.gridVisible
                    clip: true
                    model: imagePane.cardModel
                    cellWidth: 190
                    cellHeight: 164
                    boundsBehavior: Flickable.StopAtBounds
                    ScrollBar.vertical: ScrollBar {
                        id: gridScrollBar
                        policy: ScrollBar.AsNeeded
                        onPressedChanged: if (pressed) imagePane.beginManualViewportChange()
                    }
                    onDraggingChanged: if (dragging) imagePane.beginManualViewportChange()
                    onFlickingChanged: if (flicking) imagePane.beginManualViewportChange()
                    onContentYChanged: if (imagePane.dragActive) imagePane.organizationDrop=imagePane.resolveOrganizationDrop(imagePane.dragPoint)
                    onContentXChanged: if (imagePane.dragActive) imagePane.organizationDrop=imagePane.resolveOrganizationDrop(imagePane.dragPoint)
                    onWidthChanged: {
                        if (imagePane.dragActive) imagePane.organizationDrop=imagePane.resolveOrganizationDrop(imagePane.dragPoint)
                        imagePane.correctViewportAfterResize()
                    }
                    onHeightChanged: {
                        if (imagePane.dragActive) imagePane.organizationDrop=imagePane.resolveOrganizationDrop(imagePane.dragPoint)
                        imagePane.correctViewportAfterResize()
                    }
                    WheelHandler {
                        target: null
                        acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
                        onWheel: function(event) {
                            var delta = event.pixelDelta.y !== 0
                                ? event.pixelDelta.y * 2
                                : event.angleDelta.y
                            if (delta !== 0)
                                imagePane.beginManualViewportChange()
                            if (delta !== 0 && imagePane.leftGestureArmed) {
                                imagePane.leftMoved=true
                                if (event.buttons & Qt.LeftButton)
                                    imagePane.startOrganizationDrag()
                            }
                            grid.contentY = imagePane.clampGridY(grid.contentY-delta)
                            if (imagePane.dragActive)
                                imagePane.organizationDrop=imagePane.resolveOrganizationDrop(imagePane.dragPoint)
                            event.accepted = true
                        }
                    }
                    Menu {
                        id: blankGridMenu
                        objectName: "blankGridMenu"
                        onClosed: root.gridContextMenuClosed(blankGridMenu)
                        MenuItem { text: "New folder"; onTriggered: { folderNameDialog.token = ""; folderNameField.clear(); folderNameDialog.open() } }
                        MenuItem { text: "Paste"; enabled: controller.clipboardMode !== ""; onTriggered: root.requestPaste() }
                        MenuItem { text: "Undo organization"; enabled: controller.canUndoLayout && controller.layoutEditable; onTriggered: controller.layoutHistory(false) }
                        MenuItem { text: "Redo organization"; enabled: controller.canRedoLayout && controller.layoutEditable; onTriggered: controller.layoutHistory(true) }
                    }
                    delegate: Rectangle {
                        id: card
                        objectName: "grid-card-" + itemId
                        required property int itemIndex
                        required property string itemId
                        required property string sourceKind
                        readonly property bool folderCard: sourceKind === "folder"
                        required property string name
                        required property string detail
                        required property string kind
                        required property string typeLabel
                        required property string thumbnail
                        required property bool encrypted
                        required property bool unlocked
                        required property bool revealed
                        required property bool passwordAssigned
                        required property string status
                        required property bool selected
                        required property bool partiallySelected
                        required property int revealToken
                        required property string revealEffect
                        width: grid.cellWidth - 10
                        height: grid.cellHeight - 10
                        radius: 9
                        color: root.panelRaised
                        readonly property bool dropHighlighted: imagePane.organizationDrop && imagePane.organizationDrop.into && !imagePane.organizationDrop.crumb && imagePane.organizationDrop.target===itemId
                        border.width: selected || dropHighlighted ? 3 : 1
                        border.color: selected || dropHighlighted ? root.selectionColor : (status === "corrupt" ? "#d96f6f" : root.lineColor)
                        function playRevealPresentation(effect) {
                            if (!controller.settings.gradual_reveal)
                                return
                            cardRevealAnimation.stop()
                            cardCrackAnimation.stop()
                            card.opacity = 1
                            cardCrack.visible = false
                            if (effect === "crack")
                                cardCrackAnimation.restart()
                            else if (effect === "fade")
                                cardRevealAnimation.restart()
                        }
                        Component.onCompleted: {
                            if (kind === "video" && thumbnail.length === 0)
                                imagePane.videoThumbnailRequested(itemIndex)
                        }
                        SequentialAnimation {
                            id: cardRevealAnimation
                            NumberAnimation { target: card; property: "opacity"; from: 0.15; to: 1; duration: Math.max(100, root.effectDuration); easing.type: Easing.OutCubic }
                        }
                        CrackEffect {
                            id: cardCrack
                            anchors.fill: parent
                        }
                        SequentialAnimation {
                            id: cardCrackAnimation
                            ScriptAction { script: { cardCrack.visible = true; cardCrack.opacity = 1; cardCrack.progress = 0 } }
                            ParallelAnimation {
                                NumberAnimation { target: cardCrack; property: "progress"; from: 0; to: 1; duration: Math.max(100, root.effectDuration * 0.75); easing.type: Easing.OutCubic }
                                SequentialAnimation { PauseAnimation { duration: Math.max(40, root.effectDuration * 0.55) } NumberAnimation { target: cardCrack; property: "opacity"; from: 1; to: 0; duration: Math.max(80, root.effectDuration * 0.45) } }
                            }
                            ScriptAction { script: cardCrack.visible = false }
                        }
                        Image {
                            anchors.fill: parent
                            anchors.margins: 7
                            anchors.bottomMargin: 43
                            source: (kind === "image" || kind === "video") ? thumbnail : ""
                            fillMode: Image.PreserveAspectFit
                            asynchronous: true
                            cache: false
                            visible: (kind === "image" || kind === "video") && thumbnail.length > 0
                        }
                        Rectangle {
                            anchors.centerIn: parent
                            width: 34; height: 34; radius: 17
                            visible: kind === "video" && thumbnail.length > 0
                            color: "#c91a2029"; border.color: root.accentColor
                            Label { anchors.centerIn: parent; text: "▶"; color: root.textColor; font.pixelSize: 15 }
                        }
                        Column {
                            anchors.centerIn: parent
                            visible: (kind !== "image" && kind !== "video") || thumbnail.length === 0
                            spacing: 5
                            Label { anchors.horizontalCenter: parent.horizontalCenter; text: root.assetGlyph(kind, encrypted, unlocked, status); font.pixelSize: 30; color: status === "corrupt" ? "#ff8f8f" : root.accentColor }
                            Label { anchors.horizontalCenter: parent.horizontalCenter; text: status === "corrupt" ? "Corrupt capsule" : (encrypted && !unlocked ? (passwordAssigned ? "Password assigned" : "Preview locked") : typeLabel); color: root.mutedColor; font.pixelSize: 10 }
                        }
                        Rectangle {
                            anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom
                            height: 40; color: "#df11161d"
                            Column {
                                anchors.fill: parent; anchors.margins: 5; spacing: 0
                                Label { width: parent.width; text: name; elide: Text.ElideMiddle; color: root.textColor; font.pixelSize: 11; font.weight: Font.DemiBold }
                                Label { width: parent.width; text: detail; elide: Text.ElideRight; color: root.mutedColor; font.pixelSize: 9 }
                            }
                        }
                        Rectangle {
                            objectName: "reorder-marker-" + itemId
                            visible: imagePane.organizationDrop && !imagePane.organizationDrop.into && imagePane.organizationDrop.lineCard===itemId
                            x: imagePane.organizationDrop && imagePane.organizationDrop.after ? card.width+2 : 0
                            y: 1; width: 4; height: card.height-2; color: root.selectionColor; z: 100
                        }
                        MouseArea {
                            id: cardMouse
                            anchors.fill: parent
                            enabled: !imagePane.organizedGrid
                            acceptedButtons: Qt.LeftButton
                            onClicked: function(mouse) {
                                if (card.folderCard) { if (mouse.modifiers & Qt.ControlModifier) controller.toggleFolderSelection(itemId); else controller.openFolder(itemId); return }
                                if (mouse.modifiers & Qt.ShiftModifier)
                                    controller.selectTargetRange(itemIndex, Boolean(mouse.modifiers & Qt.ControlModifier))
                                else if (mouse.modifiers & Qt.ControlModifier)
                                    controller.toggleTargetSelection(itemIndex)
                                else if (imagePane.capsuleMode && unlocked && !revealed) {
                                    controller.prepareContextTarget(itemIndex)
                                    controller.revealCapsuleAt(itemIndex)
                                } else controller.focusTarget(itemIndex)
                            }
                        }
                        Rectangle {
                            anchors.top: parent.top; anchors.right: parent.right; anchors.margins: 7
                            objectName: "selection-check-" + itemId
                            z: 12; width: 22; height: 22; radius: 11
                            visible: true
                            color: selected || partiallySelected ? root.checkColor : "transparent"
                            border.color: selected ? root.checkColor : root.lineColor
                            Label { anchors.centerIn: parent; text: selected ? "✓" : (partiallySelected ? "−" : ""); color: "#10141a"; font.weight: Font.Bold }
                            MouseArea { anchors.fill: parent; enabled: !imagePane.organizedGrid; onClicked: card.folderCard ? controller.toggleFolderSelection(itemId) : controller.toggleTargetSelection(itemIndex) }
                        }
                        function openGridContext(epoch, host) {
                            if (!root.canOpenGridContext(epoch, host)) return
                            if (card.folderCard) {
                                controller.prepareFolderContext(itemId)
                                root.showGridContextMenu(imagePane.pendingTreeMode ? pendingFolderMenu : folderMenu, epoch, host)
                            } else {
                                controller.prepareContextTarget(itemIndex)
                                root.showGridContextMenu(cardMenu, epoch, host)
                            }
                        }
                        Menu {
                            id: pendingFolderMenu
                            objectName: "pending-folder-menu-" + itemId
                            onClosed: root.gridContextMenuClosed(pendingFolderMenu)
                            MenuItem { objectName: "openPendingFolderAction-" + itemId; text: "Open folder"; onTriggered: controller.openFolder(itemId) }
                            MenuItem { text: selected ? "Deselect folder" : "Select contents"; onTriggered: controller.toggleFolderSelection(itemId) }
                            MenuSeparator {}
                            MenuItem {
                                objectName: "removePendingFolderAction-" + itemId
                                text: "Remove folder from pending targets"
                                enabled: !controller.operationActive
                                onTriggered: controller.removePendingFolder(itemId)
                            }
                        }
                        Menu {
                            id: folderMenu
                            objectName: "folder-menu-" + itemId
                            onClosed: root.gridContextMenuClosed(folderMenu)
                            MenuItem { text: "Open folder"; onTriggered: controller.openFolder(itemId) }
                            MenuItem { text: "Rename folder…"; onTriggered: { folderNameDialog.token = itemId; folderNameField.text = name; folderNameDialog.open() } }
                            MenuItem { text: selected ? "Deselect folder" : "Select contents"; onTriggered: controller.toggleFolderSelection(itemId) }
                            MenuSeparator {}
                            MenuItem { text: "Copy"; onTriggered: controller.copyLayoutSelection(false) }
                            MenuItem { text: "Cut"; onTriggered: controller.copyLayoutSelection(true) }
                            MenuItem { text: "Paste"; enabled: controller.clipboardMode!==""; onTriggered: root.requestPaste() }
                            MenuItem { text: "Extract"; enabled: controller.selectedCapsuleCount>0; onTriggered: root.beginExtract(false) }
                            MenuItem { text: "Reveal / Hide"; enabled: controller.selectedCapsuleCount>0; onTriggered: controller.selectedCapsulesAllRevealed ? controller.hideSelectedCapsules() : controller.revealSelected() }
                            MenuItem { text: "Unlock"; enabled: controller.actionLockedCount>0; onTriggered: root.openRevealPanel() }
                            MenuItem { text: "Lock"; enabled: controller.actionUnlockedCount>0; onTriggered: root.requestLockSelection() }
                            MenuItem { text: "Remove capsules from HOST"; enabled: controller.selectedCapsuleCount>0 && controller.hostWritable; onTriggered: root.beginRemove(false) }
                            MenuSeparator {}
                            MenuItem { text: "Move folder…"; onTriggered: { moveDialog.token = itemId; moveDialog.open() } }
                            MenuItem { text: "Move earlier"; enabled: controller.layoutEditable && controller.gridSort === "manual" && controller.canMoveGridItem(itemId,-1); onTriggered: controller.moveGridItem(itemId,-1) }
                            MenuItem { text: "Move later"; enabled: controller.layoutEditable && controller.gridSort === "manual" && controller.canMoveGridItem(itemId,1); onTriggered: controller.moveGridItem(itemId,1) }
                            MenuSeparator {}
                            MenuItem { text: "Dissolve folder"; onTriggered: { dissolveDialog.token = itemId; dissolveDialog.open() } }
                        }
                        Menu {
                            id: cardMenu
                            objectName: "card-menu-" + itemId
                            onClosed: root.gridContextMenuClosed(cardMenu)
                            MenuItem {
                                text: selected ? "Deselect" : "Select"
                                onTriggered: controller.toggleTargetSelection(itemIndex)
                            }
                            MenuSeparator {}
                            MenuItem { visible: imagePane.capsuleMode; text: "Unlock"; enabled: controller.actionLockedCount > 0 && !controller.operationActive; onTriggered: root.openRevealPanel(true) }
                            MenuItem { visible: imagePane.capsuleMode; text: "Lock"; enabled: controller.actionUnlockedCount > 0 && !controller.operationActive; onTriggered: root.requestLockSelection() }
                            MenuItem {
                                visible: imagePane.capsuleMode
                                text: (controller.selectedCapsulesAllRevealed ? "Hide" : "Reveal") + (imagePane.selectionCount > 1 ? " (" + imagePane.selectionCount + ")" : "")
                                enabled: status !== "corrupt" && !controller.operationActive
                                onTriggered: controller.selectedCapsulesAllRevealed ? controller.hideSelectedCapsules() : controller.revealSelected()
                            }
                            MenuSeparator {}
                            MenuItem {
                                text: "Focus in Twisted Mirror"
                                visible: !root.externalOnly(kind) && kind !== "generic"
                                enabled: (!imagePane.capsuleMode || unlocked) && !controller.operationActive
                                onTriggered: controller.focusInTwistedMirror(itemIndex)
                            }
                            MenuItem {
                                text: "Open in Default Software"
                                visible: kind !== "generic"
                                enabled: !controller.operationActive
                                onTriggered: root.openExternalSelection(itemIndex)
                            }
                            MenuSeparator {}
                            MenuItem { visible: controller.organizationReady; text: "Move to folder…"; onTriggered: { moveDialog.token = ""; moveDialog.open() } }
                            MenuItem { visible: controller.organizationReady; text: "Move earlier"; enabled: controller.layoutEditable && controller.gridSort === "manual" && controller.canMoveGridItem(itemId,-1); onTriggered: controller.moveGridItem(itemId,-1) }
                            MenuItem { visible: controller.organizationReady; text: "Move later"; enabled: controller.layoutEditable && controller.gridSort === "manual" && controller.canMoveGridItem(itemId,1); onTriggered: controller.moveGridItem(itemId,1) }
                            MenuItem { visible: controller.organizationReady; text: "Cut"; onTriggered: controller.copyLayoutSelection(true) }
                            MenuItem { visible: controller.organizationReady; text: "Copy"; onTriggered: controller.copyLayoutSelection(false) }
                            MenuItem { visible: controller.organizationReady; text: "Paste"; enabled: controller.clipboardMode !== ""; onTriggered: root.requestPaste() }
                            MenuItem {
                                visible: imagePane.capsuleMode
                                text: "Protection" + (imagePane.selectionCount > 1 ? " (" + imagePane.selectionCount + ")" : "")
                                enabled: unlocked && controller.hostWritable && !controller.operationActive
                                onTriggered: protectionDialog.open()
                            }
                            MenuItem { visible: imagePane.capsuleMode; text: "Inspect Metadata"; onTriggered: controller.requestMetadata(itemIndex) }
                            MenuSeparator {}
                            MenuItem { visible: imagePane.capsuleMode; text: "Extract"; enabled: unlocked && !controller.operationActive; onTriggered: root.beginExtract(false) }
                            MenuItem { visible: imagePane.capsuleMode; text: "Remove"; enabled: controller.hostWritable && !controller.operationActive; onTriggered: root.beginRemove(false) }
                            MenuItem {
                                objectName: "removePendingSelectionAction-" + itemId
                                visible: imagePane.pendingTreeMode
                                text: imagePane.selectionCount > 1 ? "Remove checked pending targets" : "Remove from pending targets"
                                enabled: !controller.operationActive && imagePane.pendingSelection
                                onTriggered: controller.removePendingSelection()
                            }
                        }
                    }
                }
                Label {
                    anchors.centerIn: parent
                    visible: imagePane.pendingTreeMode && imagePane.gridVisible && grid.count === 0
                    text: "Empty folder"
                    color: root.mutedColor
                    font.pixelSize: 14
                }
                Column {
                    anchors.centerIn: parent
                    width: Math.min(parent.width - 40, 340)
                    spacing: 8
                    visible: !imagePane.gridVisible && imagePane.imageSource.length === 0
                    Label { width: parent.width; horizontalAlignment: Text.AlignHCenter
                        text: imagePane.capsuleMode && imagePane.itemCount > 0 && !imagePane.capsuleUnlocked
                              ? (controller.capsuleStatus === "corrupt" ? "⚠" : "🔒") : "◇"
                        color: "#596579"; font.pixelSize: 44 }
                    Label {
                        objectName: imagePane.isTargetPane ? "targetFocusPlaceholder" : "hostFocusPlaceholder"
                        width: parent.width; horizontalAlignment: Text.AlignHCenter
                        text: !imagePane.capsuleMode || imagePane.itemCount <= 0 ? imagePane.placeholder
                              : controller.focusNavigationPending ? "Revealing…"
                              : controller.capsuleStatus === "corrupt" ? "Corrupt capsule · Preview unavailable"
                              : imagePane.capsuleUnlocked ? "Hidden · Reveal" : "Unlock, then Reveal"
                        wrapMode: Text.Wrap
                        color: root.mutedColor; font.pixelSize: 14
                    }
                    Label { width: parent.width; horizontalAlignment: Text.AlignHCenter; text: imagePane.isTargetPane ? "Media, documents, archives, and generic files" : "PNG/APNG · WebP · JPEG · GIF89a · FLAC · MP4 · PDF"; color: "#697689"; font.pixelSize: 11 }
                }
                Column {
                    anchors.centerIn: parent
                    width: Math.min(parent.width - 50, 390)
                    spacing: 10
                    visible: !imagePane.gridVisible && imagePane.imageSource.length > 0 && imagePane.assetKind !== "image" && !(imagePane.assetKind === "video" && imagePane.previewSource.length > 0)
                    Label { width: parent.width; horizontalAlignment: Text.AlignHCenter; text: root.assetGlyph(imagePane.assetKind, false, true, "ready"); color: root.accentColor; font.pixelSize: 54 }
                    Label { width: parent.width; horizontalAlignment: Text.AlignHCenter; text: imagePane.paneTitle; color: root.textColor; font.pixelSize: 15; font.weight: Font.DemiBold; elide: Text.ElideMiddle }
                    Label { width: parent.width; horizontalAlignment: Text.AlignHCenter; text: imagePane.details; color: root.mutedColor; font.pixelSize: 11; elide: Text.ElideRight }
                    Row {
                        anchors.horizontalCenter: parent.horizontalCenter
                        spacing: 8
                        Button { visible: !root.externalOnly(imagePane.assetKind) && imagePane.assetKind !== "generic"; text: "Open internally"; ToolTip.visible: hovered; ToolTip.text: "Open this file in Twisted Mirror's viewer"; onClicked: imagePane.focusRequested() }
                        Button { visible: imagePane.assetKind !== "generic"; text: "Open externally"; ToolTip.visible: hovered; ToolTip.text: "Open in the default application; embedded targets open as separate working copies"; onClicked: imagePane.isTargetPane ? controller.openCurrentExternal() : controller.openExternalCopy(controller.hostFileUrl) }
                    }
                }
                Rectangle {
                    anchors.fill: parent
                    anchors.margins: 12
                    radius: 9
                    color: "#278da7ff"
                    border.color: root.accentColor
                    border.width: 2
                    visible: imageDrop.containsDrag
                    Label { anchors.centerIn: parent; text: imagePane.isTargetPane ? "Release to stage files and folders" : "Release to load"; color: root.textColor; font.pixelSize: 17; font.weight: Font.DemiBold }
                }
                DropArea {
                    id: imageDrop
                    objectName: imagePane.isTargetPane ? "targetFileFolderDropArea" : "hostDropArea"
                    anchors.fill: parent
                    enabled: !controller.operationActive
                    onDropped: function(drop) {
                        if (drop.hasUrls && drop.urls.length > 0) {
                            imagePane.filesDropped(drop.urls)
                            drop.acceptProposedAction()
                        }
                    }
                }
                MouseArea {
                    anchors.fill: parent
                    enabled: !imagePane.gridVisible && imagePane.assetKind === "image"
                    acceptedButtons: Qt.NoButton
                    onWheel: function(wheel) {
                        imagePane.zoom = Math.max(0.5, Math.min(4, imagePane.zoom * (wheel.angleDelta.y > 0 ? 1.1 : 0.9)))
                        wheel.accepted = true
                    }
                }
                Rectangle {
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.margins: 10
                    width: 87; height: 27; radius: 7
                    visible: imagePane.assetKind === "image" && !imagePane.gridVisible && imagePane.imageSource.length > 0
                    color: "#c91a2029"; border.color: "#3c4758"
                    Row {
                        anchors.centerIn: parent; spacing: 8
                        ToolButton { width: 24; height: 24; text: "−"; ToolTip.visible: hovered; ToolTip.text: "Zoom out"; onClicked: imagePane.zoom = Math.max(0.5, imagePane.zoom / 1.15) }
                        Label { width: 29; anchors.verticalCenter: parent.verticalCenter; horizontalAlignment: Text.AlignHCenter; text: Math.round(imagePane.zoom * 100) + "%"; color: root.mutedColor; font.pixelSize: 10 }
                        ToolButton { width: 24; height: 24; text: "+"; ToolTip.visible: hovered; ToolTip.text: "Zoom in"; onClicked: imagePane.zoom = Math.min(4, imagePane.zoom * 1.15) }
                    }
                }
            }
        }
    }

    header: ToolBar {
        implicitHeight: 58
        background: Rectangle { color: "#161b22"; border.color: "#303846" }
        Item {
            anchors.fill: parent
            Row {
                id: mainToolbarRow
                objectName: "mainToolbarRow"
                anchors.centerIn: parent
                spacing: root.width < 1160 ? 4 : 6
                // Measure the actual implicit widths after Qt resolves the
                // platform fonts, including fontless/offscreen fallbacks.
                // Keep a useful minimum hit target and proportionally share the
                // remaining width. Do not hide, wrap, or reorder commands.
                readonly property var naturalButtonWidths: {
                    var widths = []
                    for (var i = 0; i < children.length; i++) {
                        if (children[i].visible && children[i].toolbarCommandId)
                            widths.push(Math.max(0, children[i].implicitWidth))
                    }
                    return widths
                }
                readonly property real naturalWidthTotal: naturalButtonWidths.reduce(function(total, value) { return total + value }, 0)
                readonly property real availableButtonWidth: Math.max(0, parent.width - 16 - spacing * Math.max(0, naturalButtonWidths.length - 1))
                readonly property real buttonWidthFloor: Math.min(42, availableButtonWidth / Math.max(1, naturalButtonWidths.length))
                readonly property real floorWidthTotal: naturalButtonWidths.reduce(function(total, value) { return total + Math.min(value, buttonWidthFloor) }, 0)
                function allocatedButtonWidth(natural) {
                    if (naturalWidthTotal <= availableButtonWidth)
                        return natural
                    var base = Math.min(natural, buttonWidthFloor)
                    var flex = naturalWidthTotal - floorWidthTotal
                    if (flex <= 0)
                        return base
                    return base + (natural - base) * Math.max(0, availableButtonWidth - floorWidthTotal) / flex
                }
                function applyToolbarOrder() {
                    openTargetsMenu.close()
                    genericTargetsMenu.close()
                    var desired = controller.toolbarOrder
                    for (var i = 0; i < desired.length; i++) {
                        for (var j = i; j < toolbarButtonsModel.count; j++) {
                            if (toolbarButtonsModel.get(j).toolbarCommandId === desired[i]) {
                                if (i !== j)
                                    toolbarButtonsModel.move(j, i, 1)
                                break
                            }
                        }
                    }
                }
                Component.onCompleted: Qt.callLater(applyToolbarOrder)
                Connections { target: controller; function onToolbarOrderChanged() { mainToolbarRow.applyToolbarOrder() } }
                ObjectModel {
                    id: toolbarButtonsModel
                    MirrorButton {
                        id: genericTargetsButton
                        objectName: "genericTargetsButton"
                        toolbarCommandId: "add_files"
                        text: "Add Files"
                        operationDescription: "Add supported files or other file types (unsupported types are extract-only)"
                        enabled: !controller.operationActive
                        onClicked: genericTargetsMenu.popup(genericTargetsButton, 0, genericTargetsButton.height)
                        Menu {
                            id: genericTargetsMenu
                            objectName: "genericTargetsMenu"
                            MenuItem { objectName: "openGenericFilesAction"; text: "Add files…"; onTriggered: genericTargetDialog.open() }
                            MenuItem { objectName: "openGenericFolderAction"; text: "Add folder…"; onTriggered: genericTargetFolderDialog.open() }
                        }
                    }
                    MirrorButton { toolbarCommandId: "open_host"; text: "Open Host"; operationDescription: "Load a supported image, audio, video, or PDF host"; enabled: !controller.operationActive; onClicked: hostFileDialog.open() }
                    MirrorButton {
                        id: openTargetsButton
                        objectName: "openTargetsButton"
                        toolbarCommandId: "open_targets"; text: "Open Targets"
                        operationDescription: "Add supported files or recursively stage a folder"
                        enabled: !controller.operationActive
                        onClicked: openTargetsMenu.popup(openTargetsButton, 0, openTargetsButton.height)
                        Menu {
                            id: openTargetsMenu
                            objectName: "openTargetsMenu"
                            MenuItem { objectName: "openTargetFilesAction"; text: "Open files…"; onTriggered: targetFileDialog.open() }
                            MenuItem { objectName: "openTargetFolderAction"; text: "Open folder…"; onTriggered: targetFolderDialog.open() }
                        }
                    }
                    MirrorButton {
                        objectName: "saveTargetLayoutButton"
                        toolbarCommandId: "save_layout"; text: "Save Layout"
                        enabled: controller.layoutCanSave
                        operationDescription: (controller.legacyLayoutImported ? "Embed imported legacy layout in HOST" :
                                      "Commit the current HOST's embedded TARGET layout") +
                                      (controller.shortcut("layout_save") ? " (" + controller.shortcut("layout_save") + ")" : "")
                        onClicked: controller.saveLayout()
                    }
                    MirrorButton { toolbarCommandId: "embed"; text: "Embed"; operationDescription: "Write pending targets into a separate file of the same host format"; enabled: controller.hostWritable && controller.hasTarget && !controller.operationActive; onClicked: root.beginEmbed() }
                    MirrorButton { objectName: "lockPanelButton"; toolbarCommandId: "lock_panel"; text: "[Un]Lock All"; operationDescription: controller.lockedCapsuleCount > 0 ? "Open the password-slot panel" : "Review unlocked capsules or reset their session keys"; enabled: controller.hasCapsule && !controller.operationActive; onClicked: root.openRevealPanel() }
                    MirrorButton { toolbarCommandId: "extract_all"; text: "Extract All"; operationDescription: "Restore every unlocked target"; enabled: controller.hasCapsule && !controller.operationActive; onClicked: root.beginExtract(true) }
                    MirrorButton { toolbarCommandId: "remove_all"; text: "Remove All"; operationDescription: "Remove every Twisted Mirror capsule"; enabled: controller.hasCapsule && controller.hostWritable && !controller.operationActive; onClicked: root.beginRemove(true) }
                    MirrorButton { toolbarCommandId: "verify"; text: "Verify"; operationDescription: "Fully decode and hash-check the current capsule"; enabled: controller.hasCapsule && !controller.operationActive; onClicked: controller.verify("") }
                    MirrorButton { toolbarCommandId: "manifest"; text: "Manifest"; operationDescription: "Show the current capsule manifest"; enabled: controller.hasCapsule; onClicked: bottomTabs.currentIndex = 1 }
                    MirrorButton { toolbarCommandId: "edit_metadata"; text: "Edit Metadata"; operationDescription: "Inspect host records and safely edit supported metadata"; enabled: controller.hasHost && !controller.operationActive; onClicked: controller.requestMetadata(-1) }
                    MirrorButton { toolbarCommandId: "settings"; text: "Settings"; operationDescription: "Change persistent application settings"; onClicked: settingsDialog.open() }
                }
                Repeater { model: toolbarButtonsModel }
            }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 9
        SplitView {
            id: imageSplit
            Layout.fillWidth: true
            Layout.fillHeight: true
            orientation: Qt.Horizontal
            ImagePane {
                id: hostPane
                SplitView.preferredWidth: imageSplit.width * (controller.settings.split_ratio || 0.5)
                SplitView.minimumWidth: 350
                paneTitle: controller.hostTitle
                details: controller.hostDetails
                imageSource: controller.hostSource
                assetKind: controller.hostKind
                previewSource: controller.hostKind === "image" ? imageSource : ""
                itemCount: controller.hasHost ? 1 : 0
                revealAllVisible: controller.hasCapsule
                revealAllRunning: controller.revealProcessActive
                placeholder: "Drop or open a supported host"
                onFocusRequested: root.openHostViewer()
                onFilesDropped: function(urls) { controller.loadHost(urls[0]) }
                onClearRequested: controller.clearHost()
                onRevealAllRequested: controller.revealProcessActive
                    ? controller.interruptRevealProcess()
                    : controller.revealAllUnlocked()
            }
            ImagePane {
                id: targetPane
                objectName: "targetImagePane"
                SplitView.fillWidth: true
                SplitView.minimumWidth: 520
                paneTitle: controller.targetTitle
                details: controller.targetDetails
                imageSource: controller.targetSource
                previewSource: controller.targetPreviewSource
                assetKind: controller.currentTargetKind
                itemCount: controller.pendingTreeReady ? controller.pendingEntryCount : controller.targetCount
                placeholder: "Drop or open target files or folders"
                allowFocus: !root.externalOnly(controller.currentTargetKind) && controller.currentTargetKind !== "generic"
                isTargetPane: true
                capsuleMode: controller.currentTargetIsCapsule
                capsuleEncrypted: controller.capsuleEncrypted
                capsuleUnlocked: controller.currentCapsuleUnlocked
                pendingEncryption: !controller.currentTargetIsCapsule && controller.hasTarget && controller.settings.encryption_enabled
                passwordAssigned: controller.currentTargetPasswordAssigned
                gridVisible: controller.targetGridVisible
                selectionCount: controller.currentTargetIsCapsule
                    ? controller.selectedCapsuleCount
                    : controller.selectedPendingTargetCount
                selectedAllRevealed: controller.selectedCapsulesAllRevealed
                cardModel: controller.targetModel
                navigationVisible: controller.canNavigateTarget && !controller.targetGridVisible
                positionText: controller.targetPosition
                onFilesDropped: function(urls) { controller.loadTargets(urls) }
                onClearRequested: {
                    if (controller.pendingTreeReady && (controller.selectedPendingTargetCount > 0 || controller.pendingFolderSelected))
                        controller.removePendingSelection()
                    else
                        controller.clearTarget()
                }
                onClearAllRequested: controller.clearAllTargets()
                onFocusRequested: root.openCurrentFocus()
                onPreviousRequested: controller.previousTarget()
                onNextRequested: controller.nextTarget()
                onGridRequested: controller.showTargetGrid()
                onUnlockRequested: function(password) { root.requestUnlock(password) }
                onRevealRequested: {
                    if (controller.selectedCapsulesAllRevealed)
                        controller.hideSelectedCapsules()
                    else
                        controller.revealSelected()
                }
                onExtractRequested: root.beginExtract(false)
                onRemoveRequested: root.beginRemove(false)
                onPasswordAssignmentRequested: function(password, confirmation, scope) {
                    controller.assignTargetPassword(controller.targetIndex, password, confirmation, scope)
                }
                onPasswordClearRequested: controller.clearTargetPassword(controller.targetIndex)
                onVideoThumbnailRequested: function(index) { controller.requestVideoThumbnail(index) }
            }
        }

        Shortcut { sequence: controller.shortcut("rename_folder"); enabled: root.layoutShortcutsEnabled && controller.selectedFolderToken.length>0; onActivated: { folderNameDialog.token=controller.selectedFolderToken; folderNameField.text=controller.selectedFolderName; folderNameDialog.open() } }
        Shortcut { sequence: controller.shortcut("open_folder"); enabled: (root.layoutShortcutsEnabled || root.pendingTreeShortcutsEnabled) && controller.selectedFolderToken.length>0; onActivated: { controller.openFolder(controller.selectedFolderToken) } }
        Shortcut { sequence: controller.shortcut("dissolve_folder"); enabled: root.layoutShortcutsEnabled && controller.selectedFolderToken.length>0; onActivated: { dissolveDialog.token=controller.selectedFolderToken; dissolveDialog.open() } }
        Shortcut { sequence: controller.shortcut("move_earlier"); enabled: root.layoutShortcutsEnabled && controller.selectedLayoutToken.length>0 && controller.gridSort==='manual' && controller.canMoveGridItem(controller.selectedLayoutToken,-1); onActivated: { controller.moveGridItem(controller.selectedLayoutToken,-1) } }
        Shortcut { sequence: controller.shortcut("move_later"); enabled: root.layoutShortcutsEnabled && controller.selectedLayoutToken.length>0 && controller.gridSort==='manual' && controller.canMoveGridItem(controller.selectedLayoutToken,1); onActivated: { controller.moveGridItem(controller.selectedLayoutToken,1) } }
        Shortcut { sequence: controller.shortcut("layout_cut"); enabled: root.layoutShortcutsEnabled; onActivated: controller.copyLayoutSelection(true) }
        Shortcut { sequence: controller.shortcut("layout_copy"); enabled: root.layoutShortcutsEnabled; onActivated: controller.copyLayoutSelection(false) }
        Shortcut { sequence: controller.shortcut("layout_paste"); enabled: root.layoutShortcutsEnabled; onActivated: root.requestPaste() }
        Shortcut { sequence: controller.shortcut("layout_undo"); enabled: root.layoutShortcutsEnabled; onActivated: controller.layoutHistory(false) }
        Shortcut { sequence: controller.shortcut("layout_redo"); enabled: root.layoutShortcutsEnabled; onActivated: controller.layoutHistory(true) }
        Shortcut { sequence: controller.shortcut("layout_save"); enabled: controller.layoutCanSave && root.contextInputScopeActive && !root.editingText && !targetPane.passwordInputActive; onActivated: controller.saveLayout() }
        Shortcut { sequence: controller.shortcut("new_folder"); enabled: root.layoutShortcutsEnabled; onActivated: { root.newFolder() } }
        Shortcut { sequence: controller.shortcut("parent_folder"); enabled: root.layoutShortcutsEnabled || (root.pendingTreeShortcutsEnabled && controller.currentFolderId.length>0); onActivated: { controller.openParentFolder() } }
        Shortcut { sequence: controller.shortcut("move_folder"); enabled: root.layoutShortcutsEnabled; onActivated: { moveDialog.token=""; moveDialog.open() } }
        Shortcut {
            sequence: controller.shortcut("select_all")
            enabled: !root.editingText && controller.targetGridVisible && !root.editingText
            onActivated: controller.selectAllCapsules()
        }
        Shortcut {
            sequence: controller.shortcut("deselect_all")
            enabled: !root.editingText && controller.targetGridVisible && !root.editingText
            onActivated: controller.clearCapsuleSelection()
        }
        Shortcut {
            sequence: controller.shortcut("toggle_selection")
            enabled: !root.editingText && controller.targetGridVisible && !targetPane.passwordInputActive && !noticeDialog.opened &&
                (controller.currentTargetIsCapsule || controller.hasCurrentPendingTarget)
            onActivated: controller.toggleTargetSelection(controller.targetIndex)
        }
        Shortcut {
            sequence: controller.shortcut("focus_current")
            enabled: !root.editingText && controller.targetGridVisible && !targetPane.passwordInputActive && !noticeDialog.opened &&
                (controller.currentTargetIsCapsule || controller.hasCurrentPendingTarget)
            onActivated: controller.focusTarget(controller.targetIndex)
        }
        Shortcut {
            sequence: controller.shortcut("return_grid")
            enabled: !root.editingText && !controller.targetGridVisible && (controller.canNavigateTarget || controller.currentTargetIsCapsule || controller.pendingTreeReady)
            onActivated: controller.showTargetGrid()
        }
        Shortcut { sequence: controller.shortcut("first_target"); enabled: !root.editingText && controller.canNavigateTarget && controller.targetNavigationAllowed && !targetPane.passwordInputActive; onActivated: controller.firstTarget() }
        Shortcut { sequence: controller.shortcut("last_target"); enabled: !root.editingText && controller.canNavigateTarget && controller.targetNavigationAllowed && !targetPane.passwordInputActive; onActivated: controller.lastTarget() }
        Shortcut { sequence: controller.shortcut("grid_page_up"); enabled: !root.editingText && controller.targetGridVisible; onActivated: targetPane.scrollGridPage(-1) }
        Shortcut { sequence: controller.shortcut("grid_page_down"); enabled: !root.editingText && controller.targetGridVisible; onActivated: targetPane.scrollGridPage(1) }
        Shortcut { sequence: controller.shortcut("reveal_hide"); enabled: !root.editingText && controller.currentTargetIsCapsule && controller.selectedCapsuleCount > 0 && !controller.operationActive; onActivated: controller.selectedCapsulesAllRevealed ? controller.hideSelectedCapsules() : controller.revealSelected() }
        Shortcut { sequence: controller.shortcut("unlock_panel"); enabled: !root.editingText && controller.hasCapsule && !controller.busy; onActivated: root.openRevealPanel() }
        Shortcut { sequence: controller.shortcut("reveal_all"); enabled: !root.editingText && controller.hasCapsule && !controller.busy; onActivated: controller.revealAllUnlocked() }
        Shortcut { sequence: controller.shortcut("extract_selected"); enabled: !root.editingText && controller.currentTargetIsCapsule && controller.selectedCapsuleCount > 0 && !controller.busy; onActivated: root.beginExtract(false) }
        Shortcut { sequence: controller.shortcut("locate_metadata"); enabled: !root.editingText && controller.currentTargetIsCapsule; onActivated: controller.requestMetadata(controller.capsuleIndex) }
        Shortcut {
            sequence: controller.shortcut("remove_selected")
            enabled: (!root.editingText && controller.currentTargetIsCapsule && controller.hostWritable && controller.selectedCapsuleCount > 0 && !controller.operationActive) ||
                (root.pendingTreeShortcutsEnabled && (controller.selectedPendingTargetCount > 0 || controller.pendingFolderSelected))
            onActivated: controller.pendingTreeReady ? controller.removePendingSelection() : root.beginRemove(false)
        }
        Shortcut {
            sequence: controller.shortcut("previous_target")
            enabled: !root.editingText && controller.canNavigateTarget && controller.targetNavigationAllowed && !targetPane.passwordInputActive && !noticeDialog.opened
            onActivated: controller.previousTarget()
        }
        Shortcut {
            sequence: controller.shortcut("next_target")
            enabled: !root.editingText && controller.canNavigateTarget && controller.targetNavigationAllowed && !targetPane.passwordInputActive && !noticeDialog.opened
            onActivated: controller.nextTarget()
        }

        CrackEffect {
            id: crackEffect
            parent: targetPane.viewportItem
            anchors.fill: parent
        }

        Frame {
            Layout.fillWidth: true
            Layout.preferredHeight: root.revealPanelOpen ? 270 : 220
            padding: 0
            background: Rectangle { color: root.panelColor; radius: 9; border.color: root.lineColor }
            ColumnLayout {
                anchors.fill: parent
                spacing: 0
                TabBar {
                    id: bottomTabs
                    Layout.fillWidth: true
                    Layout.preferredHeight: 37
                    background: Rectangle { color: "#202630"; radius: 8 }
                    TabButton { text: "Reference" }
                    TabButton { text: "Manifest" }
                    TabButton { text: "Diagnostics" }
                    TabButton { text: "Operation Log" }
                    TabButton { text: "Lock"; visible: root.revealPanelOpen }
                }
                StackLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    currentIndex: bottomTabs.currentIndex
                    ScrollView {
                        id: referenceScroll
                        clip: true
                        ScrollBar.vertical.policy: ScrollBar.AsNeeded
                        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                        TextArea { width: referenceScroll.availableWidth; implicitHeight: contentHeight + topPadding + bottomPadding; text: controller.summaryText; readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap; color: root.textColor; background: Rectangle { color: "#12161c" } padding: 12 }
                    }
                    ScrollView {
                        id: manifestScroll
                        clip: true
                        ScrollBar.vertical.policy: ScrollBar.AsNeeded
                        ScrollBar.horizontal.policy: ScrollBar.AsNeeded
                        TextArea { width: Math.max(manifestScroll.availableWidth, contentWidth + leftPadding + rightPadding); implicitHeight: contentHeight + topPadding + bottomPadding; text: controller.manifestText; readOnly: true; selectByMouse: true; wrapMode: TextEdit.NoWrap; font.family: "monospace"; color: root.textColor; background: Rectangle { color: "#12161c" } padding: 12 }
                    }
                    ScrollView {
                        id: diagnosticsScroll
                        clip: true
                        ScrollBar.vertical.policy: ScrollBar.AsNeeded
                        ScrollBar.horizontal.policy: ScrollBar.AlwaysOff
                        TextArea { width: diagnosticsScroll.availableWidth; implicitHeight: contentHeight + topPadding + bottomPadding; text: controller.diagnosticsText; readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap; font.family: "monospace"; color: root.textColor; background: Rectangle { color: "#12161c" } padding: 12 }
                    }
                    ScrollView {
                        id: operationLogScroll
                        clip: true
                        ScrollBar.vertical.policy: ScrollBar.AsNeeded
                        ScrollBar.horizontal.policy: ScrollBar.AsNeeded
                        TextArea { width: Math.max(operationLogScroll.availableWidth, contentWidth + leftPadding + rightPadding); implicitHeight: contentHeight + topPadding + bottomPadding; text: controller.logText; readOnly: true; selectByMouse: true; wrapMode: TextEdit.NoWrap; font.family: "monospace"; color: root.textColor; background: Rectangle { color: "#12161c" } padding: 12 }
                    }
                    Item {
                        ColumnLayout {
                            anchors.fill: parent
                            anchors.margins: 9
                            spacing: 6
                            RowLayout {
                                Layout.fillWidth: true
                                Label { Layout.fillWidth: true; text: "Password clusters"; color: root.textColor; font.pixelSize: 14; font.weight: Font.DemiBold }
                                Label { text: controller.unlockedCapsuleCount + " / " + controller.capsuleCount + " unlocked"; color: root.mutedColor; font.pixelSize: 10 }
                                HeaderButton { text: "Close"; ToolTip.visible: hovered; ToolTip.text: "Close the Lock panel"; onClicked: root.closeRevealPanel(true) }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                TextField {
                                    id: unifiedPanelPassword
                                    objectName: "unifiedPanelPassword"
                                    Layout.fillWidth: true
                                    enabled: controller.lockedCapsuleCount>0 && !controller.operationActive
                                    placeholderText: controller.lockedCapsuleCount>0 ? "Unlock matching clusters" : "All Unlocked"
                                    text: root.unifiedPasswordDraft
                                    echoMode: TextInput.Password; passwordMaskDelay: 0
                                    onTextEdited: root.unifiedPasswordDraft=text
                                    onAccepted: root.requestUnlock(text)
                                }
                                HeaderButton { text: "Unlock"; enabled: unifiedPanelPassword.enabled && unifiedPanelPassword.text.length>0; onClicked: root.requestUnlock(unifiedPanelPassword.text) }
                            }
                            ScrollView {
                                id: revealRowsScroll
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                clip: true
                                contentWidth: availableWidth
                                ScrollBar.vertical.policy: ScrollBar.AsNeeded
                                ColumnLayout {
                                    width: revealRowsScroll.availableWidth
                                    spacing: 5
                                    Repeater {
                                        id: revealPasswordRepeater
                                        model: controller.passwordClusters
                                        delegate: Rectangle {
                                            required property var modelData
                                            property string capsuleId: modelData ? (modelData.capsule_id || "") : ""
                                            property int capsuleIndex: modelData ? (modelData.index ?? -1) : -1
                                            property int clearGeneration: root.revealClearGeneration
                                            Layout.fillWidth: true
                                            Layout.preferredHeight: 48
                                            radius: 7
                                            color: "#1d232d"
                                            border.color: root.lineColor
                                            onClearGenerationChanged: rowPassword.clear()
                                            RowLayout {
                                                anchors.fill: parent
                                                anchors.margins: 7
                                                spacing: 8
                                                ColumnLayout {
                                                    Layout.fillWidth: true
                                                    spacing: 0
                                                    Label { Layout.fillWidth: true; text: modelData ? modelData.name : ""; color: root.textColor; font.weight: Font.DemiBold; font.pixelSize: 10; elide: Text.ElideMiddle }
                                                    Label { Layout.fillWidth: true; text: modelData ? modelData.detail : ""; color: root.mutedColor; font.pixelSize: 9; elide: Text.ElideRight }
                                                }
                                                TextField {
                                                    id: rowPassword
                                                    objectName: "clusterPassword-" + capsuleId
                                                    Layout.preferredWidth: Math.min(250, revealRowsScroll.availableWidth * 0.35)
                                                    echoMode: TextInput.Password
                                                    passwordMaskDelay: 0
                                                    enabled: modelData.locked && !controller.operationActive
                                                    placeholderText: modelData.locked ? "Password" : "Unlocked"
                                                    onAccepted: { root.pendingContextOpen = ""; controller.unlockCluster(capsuleId, text, root.pendingExtractScope.length === 0); clear() }
                                                }
                                                HeaderButton { text: "Unlock"; enabled: rowPassword.enabled && rowPassword.text.length > 0; onClicked: { root.pendingContextOpen = ""; controller.unlockCluster(capsuleId,rowPassword.text,root.pendingExtractScope.length === 0); rowPassword.clear() } }
                                            }
                                        }
                                    }
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                HeaderButton {
                                    text: "Clear Inputs"
                                    ToolTip.visible: hovered
                                    ToolTip.text: "Clear every password field in this panel"
                                    enabled: revealPasswordRepeater.count > 0 && !controller.busy
                                    onClicked: {
                                        root.unifiedPasswordDraft = ""
                                        root.revealClearGeneration += 1
                                    }
                                }
                                HeaderButton {
                                    text: "Lock All"
                                    enabled: controller.protectedUnlockedCount > 0 && !controller.busy
                                    ToolTip.visible: hovered
                                    ToolTip.text: "Forget cached passwords and lock protected capsules again"
                                    onClicked: controller.lockAllCapsules()
                                }
                                Item { Layout.fillWidth: true }
                            }
                        }
                    }
                }
            }
        }

        RowLayout {
            objectName: "bottomStatusRow"
            Layout.fillWidth: true
            Layout.preferredHeight: 26
            BusyIndicator { running: controller.operationActive; visible: running; Layout.preferredWidth: 22; Layout.preferredHeight: 22 }
            Row {
                id: leftStatus
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                Layout.preferredHeight: 26
                spacing: 6
                clip: true
                // Keep the layout status/recovery action next to the operation
                // label, even when a long job name needs to be elided.
                readonly property real layoutReserve: (layoutStatus.visible ? layoutSeparator.implicitWidth + layoutStatus.implicitWidth + 2 * spacing : 0) +
                                                       (layoutRecovery.visible ? layoutRecovery.implicitWidth + spacing : 0)
                Label {
                    id: operationStatusLabel
                    objectName: "operationStatusLabel"
                    anchors.verticalCenter: parent.verticalCenter
                    width: Math.max(0, Math.min(implicitWidth, leftStatus.width - leftStatus.layoutReserve))
                    text: controller.revealProcessActive ? controller.revealProcessText : controller.statusText
                    color: controller.operationActive ? root.accentColor : root.mutedColor
                    font.pixelSize: 11
                    elide: Text.ElideRight
                    HoverHandler { id: operationStatusHover }
                    BoundedToolTip { text: operationStatusLabel.text; visible: operationStatusHover.hovered && operationStatusLabel.truncated }
                }
                Label {
                    id: layoutSeparator
                    objectName: "layoutStatusSeparator"
                    anchors.verticalCenter: parent.verticalCenter
                    visible: layoutStatus.visible
                    text: "·"
                    color: root.mutedColor
                    font.pixelSize: 11
                }
                Label {
                    id: layoutStatus
                    objectName: "layoutSaveStatus"
                    anchors.verticalCenter: parent.verticalCenter
                    visible: controller.layoutSaveStatus.length > 0
                    text: controller.layoutSaveStatus + (controller.layoutFastSave && controller.layoutAvailable ? " · Fast MKV" : "")
                    color: controller.layoutSaveFailed ? "#e06c75" : (controller.layoutSaving ? root.accentColor : (controller.layoutDirty || controller.legacyLayoutImported ? "#e5b46a" : root.mutedColor))
                    font.pixelSize: 11
                    elide: Text.ElideRight
                    width: Math.max(0, Math.min(implicitWidth, leftStatus.width - layoutSeparator.implicitWidth - 2 * leftStatus.spacing - (layoutRecovery.visible ? layoutRecovery.implicitWidth + leftStatus.spacing : 0)))
                    HoverHandler { id: layoutStatusHover }
                    BoundedToolTip { text: layoutStatus.text; visible: layoutStatusHover.hovered && layoutStatus.truncated }
                }
                HeaderButton {
                    id: layoutRecovery
                    objectName: "layoutReloadKeepButton"
                    anchors.verticalCenter: parent.verticalCenter
                    height: 26
                    text: "Reload + keep"
                    visible: controller.layoutRebaseAvailable
                    hoverEnabled: true
                    onClicked: layoutRebaseDialog.open()
                    ToolTip.visible: hovered
                    ToolTip.text: "Reload the HOST while keeping unsaved layout edits"
                }
            }
            Label { objectName: "capsuleStatusLabel"; text: controller.hasCapsule ? (controller.capsuleCount + " capsule" + (controller.capsuleCount === 1 ? "" : "s") + " · " + controller.capsuleStatus) : "No capsule"; color: root.mutedColor; font.pixelSize: 11 }
        }
        ProgressBar {
            id: operationProgress
            Layout.fillWidth: true
            Layout.preferredHeight: controller.operationActive ? 6 : 3
            from: 0
            to: controller.progressMaximum > 0 ? controller.progressMaximum : 1
            value: controller.progressMaximum > 0 ? controller.progressValue : 0
            indeterminate: controller.progressIndeterminate
            background: Rectangle { color: "#222936"; radius: 2 }
            contentItem: Item {
                implicitHeight: 5
                Rectangle {
                    width: operationProgress.indeterminate
                        ? parent.width * 0.28
                        : parent.width * operationProgress.visualPosition
                    height: parent.height
                    radius: 2
                    color: controller.progressTone === "green" ? "#55c99a"
                         : (controller.progressTone === "yellow" ? "#e8c85a"
                         : (controller.progressTone === "red" ? "#e06c75" : "#5da9e9"))
                    SequentialAnimation on x {
                        running: operationProgress.indeterminate && controller.operationActive
                        loops: Animation.Infinite
                        NumberAnimation { from: 0; to: operationProgress.width * 0.72; duration: 900; easing.type: Easing.InOutQuad }
                    }
                }
            }
            ToolTip.visible: hovered
            ToolTip.text: controller.statusText
            TapHandler { enabled: controller.canCancel; onTapped: controller.cancelOperation() }
        }
    }

    MediaPlayer {
        id: crackPlayer
        source: controller.crackSoundUrl
        audioOutput: AudioOutput { volume: controller.settings.master_sound_enabled && controller.settings.crack_sound_enabled ? ((controller.settings.crack_volume || 0) / 100) * root.revealSoundScale : 0 }
    }
    MediaPlayer {
        id: whooshPlayer
        source: controller.whooshSoundUrl
        audioOutput: AudioOutput { volume: controller.settings.master_sound_enabled && controller.settings.whoosh_sound_enabled ? ((controller.settings.whoosh_volume || 0) / 100) * root.revealSoundScale : 0 }
    }

    SequentialAnimation {
        id: crackAnimation
        ScriptAction { script: { targetPane.contentOpacity = 0; crackEffect.visible = true; crackEffect.opacity = 1; crackEffect.progress = 0 } }
        ParallelAnimation {
            NumberAnimation { target: crackEffect; property: "progress"; from: 0; to: 1; duration: Math.max(1, root.effectDuration * 0.78); easing.type: Easing.OutCubic }
            SequentialAnimation { PauseAnimation { duration: Math.max(1, root.effectDuration * 0.37) } NumberAnimation { target: targetPane; property: "contentOpacity"; from: 0; to: 1; duration: Math.max(1, root.effectDuration * 0.63); easing.type: Easing.InOutQuad } }
            SequentialAnimation { PauseAnimation { duration: Math.max(1, root.effectDuration * 0.65) } NumberAnimation { target: crackEffect; property: "opacity"; from: 1; to: 0; duration: Math.max(1, root.effectDuration * 0.35); easing.type: Easing.InQuad } }
        }
        ScriptAction { script: { crackEffect.visible = false; crackEffect.opacity = 1 } }
    }
    SequentialAnimation {
        id: fadeAnimation
        ScriptAction { script: targetPane.contentOpacity = 0 }
        NumberAnimation { target: targetPane; property: "contentOpacity"; from: 0; to: 1; duration: Math.max(1, root.effectDuration); easing.type: Easing.InOutQuad }
    }

    FileDialog { id: hostFileDialog; title: "Open host"; fileMode: FileDialog.OpenFile; nameFilters: ["Supported hosts (*.png *.apng *.webp *.jpg *.jpeg *.gif *.flac *.mp4 *.m4v *.mkv *.pdf)", "All files (*)"]; onAccepted: controller.loadHost(selectedFile) }
    FileDialog {
        id: targetFileDialog
        objectName: "targetFileDialog"
        title: "Open target files"
        fileMode: FileDialog.OpenFiles
        nameFilters: [
            "Supported targets (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff *.avif *.heic *.txt *.md *.markdown *.log *.csv *.tsv *.json *.jsonl *.xml *.yaml *.yml *.ini *.cfg *.conf *.rtf *.epub *.fb2 *.fb2.zip *.pdf *.djvu *.djv *.mp3 *.ogg *.opus *.wav *.flac *.m4a *.aac *.wma *.mp4 *.m4v *.mkv *.webm *.mov *.zip *.rar *.7z *.tar *.tar.gz *.tar.xz *.tar.zst *.docx *.xlsx *.pptx *.odt *.ods *.odp)",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff *.avif *.heic)",
            "Documents and ebooks (*.txt *.md *.markdown *.log *.csv *.tsv *.json *.jsonl *.xml *.yaml *.yml *.ini *.cfg *.conf *.rtf *.epub *.fb2 *.fb2.zip *.pdf *.djvu *.djv)",
            "Audio (*.mp3 *.ogg *.opus *.wav *.flac *.m4a *.aac *.wma)",
            "Video (*.mp4 *.m4v *.mkv *.webm *.mov)",
            "Archives (*.zip *.rar *.7z *.tar *.tar.gz *.tar.xz *.tar.zst)",
            "Office documents (*.docx *.xlsx *.pptx *.odt *.ods *.odp)",
            "All files (*)"
        ]
        onAccepted: controller.loadTargets(selectedFiles)
    }
    FolderDialog { id: targetFolderDialog; objectName: "targetFolderDialog"; title: "Add supported files from folder and subfolders"; onAccepted: controller.loadTargetFolder(selectedFolder) }
    FileDialog { id: genericTargetDialog; objectName: "genericTargetDialog"; title: "Add files (other types are extract-only)"; fileMode: FileDialog.OpenFiles; nameFilters: ["All files (*)"]; onAccepted: controller.loadGenericTargets(selectedFiles) }
    FolderDialog { id: genericTargetFolderDialog; objectName: "genericTargetFolderDialog"; title: "Add folder and subfolders (all file types)"; onAccepted: controller.loadGenericTargetFolder(selectedFolder) }
    FileDialog { id: embedFileDialog; title: "Save Twisted Mirror host"; fileMode: FileDialog.SaveFile; defaultSuffix: controller.hostSuffix; nameFilters: ["Host file (*." + controller.hostSuffix + ")"]; onAccepted: controller.embed(selectedFile, "", "", root.pendingAppend) }
    FileDialog { id: cleanFileDialog; title: "Save capsule-removal result"; fileMode: FileDialog.SaveFile; defaultSuffix: controller.hostSuffix; nameFilters: ["Host file (*." + controller.hostSuffix + ")"]; onAccepted: { if (root.pendingRemoveAll) controller.removeAllCapsules(selectedFile); else controller.removeSelectedCapsules(selectedFile) } }
    FolderDialog { id: extractFolderDialog; title: root.extractDialogAll ? "Choose folder for all extracted targets" : "Choose folder for selected targets"; onAccepted: { if (root.extractDialogAll) controller.extractAllToFolder(selectedFolder); else controller.extractIdsToFolder(root.pendingExtractIds, selectedFolder) } }
    FolderDialog { id: embeddedSettingsFolderDialog; title: "Choose embedded-output folder"; onAccepted: embeddedOutputFolderField.text = controller.localPath(selectedFolder) }
    FolderDialog { id: extractedSettingsFolderDialog; title: "Choose extracted-output folder"; onAccepted: extractedOutputFolderField.text = controller.localPath(selectedFolder) }

    Dialog {
        id: embedModeDialog
        title: "Existing embedded targets"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: 500
        contentItem: ColumnLayout {
            spacing: 12
            Label { Layout.fillWidth: true; text: "This host already contains " + controller.capsuleCount + " embedded target(s). Add the new targets or replace the current collection?"; wrapMode: Text.Wrap; color: root.textColor }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                Button { text: "Cancel"; onClicked: embedModeDialog.close() }
                Button { text: "Replace"; onClicked: { root.pendingAppend = false; embedModeDialog.close(); root.continueEmbed() } }
                Button { text: "Add"; highlighted: true; onClicked: { root.pendingAppend = true; embedModeDialog.close(); root.continueEmbed() } }
            }
        }
    }

    Dialog {
        id: contextUnlockDialog
        title: "Unlock capsule"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(430, root.width - 50)
        standardButtons: Dialog.Ok | Dialog.Cancel
        onOpened: contextUnlockPassword.forceActiveFocus()
        onAccepted: {
            root.pendingContextOpen = ""
            controller.unlockCapsule(root.contextActionIndex, contextUnlockPassword.text, root.pendingExtractScope.length === 0)
            contextUnlockPassword.clear()
        }
        contentItem: ColumnLayout {
            spacing: 8
            Label { Layout.fillWidth: true; text: "Enter the password for this capsule. A successful password unlocks other capsules in the same password slot."; wrapMode: Text.Wrap; color: root.mutedColor }
            TextField {
                id: contextUnlockPassword
                Layout.fillWidth: true
                placeholderText: "Password"
                echoMode: TextInput.Password
                onAccepted: contextUnlockDialog.accept()
            }
        }
    }

    Dialog {
        id: protectionDialog
        title: "Edit Protection"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(500, root.width - 50)
        standardButtons: Dialog.Ok | Dialog.Cancel
        onOpened: { protectionPassword.clear(); protectionConfirmation.clear() }
        onAccepted: controller.changeSelectedProtection(
            protectionPassword.text,
            protectionConfirmation.text
        )
        contentItem: ColumnLayout {
            spacing: 8
            Label { Layout.fillWidth: true; text: "Set a new password for the current Grid selection. Leave both fields blank to remove protection. Selected capsules must already be unlocked."; wrapMode: Text.Wrap; color: root.mutedColor }
            TextField { id: protectionPassword; Layout.fillWidth: true; placeholderText: "New password (blank removes protection)"; echoMode: TextInput.Password }
            TextField { id: protectionConfirmation; Layout.fillWidth: true; placeholderText: "Repeat new password"; echoMode: TextInput.Password; onAccepted: protectionDialog.accept() }
        }
    }

    Dialog {
        id: lockRippleDialog; modal: true; title: "Lock shared password groups"; anchors.centerIn: Overlay.overlay
        width: Math.min(390,root.width-40)
        standardButtons: Dialog.Yes | Dialog.No
        contentItem: Label { wrapMode: Text.Wrap; text: "This also locks " + controller.lockRippleCount + " unchecked capsule(s) sharing these keys. Continue?" }
        onAccepted: controller.lockSelectedCapsules()
    }
    Dialog {
        id: externalBatchDialog; modal: true; title: "Open selected files"; anchors.centerIn: Overlay.overlay
        standardButtons: Dialog.Yes | Dialog.No
        Label { width: 350; wrapMode: Text.Wrap; text: "Open every accessible selected file in its default application?" }
        onAccepted: controller.openSelectionExternal(root.contextActionIndex)
    }
    Dialog {
        id: folderNameDialog; objectName: "folderNameDialog"; property string token: ""; modal: true; anchors.centerIn: Overlay.overlay
        title: token ? "Rename folder" : "New TARGET folder"; standardButtons: Dialog.Ok | Dialog.Cancel
        width: Math.min(440, root.width-40)
        TextField { id: folderNameField; objectName: "folderNameField"; width: folderNameDialog.availableWidth; placeholderText: "Folder name"; selectByMouse: true; onAccepted: folderNameDialog.accept() }
        onOpened: folderNameField.forceActiveFocus()
        onAccepted: { if (token) controller.renameFolder(token,folderNameField.text); else controller.createFolder(folderNameField.text) }
    }
    Dialog {
        id: dissolveDialog; property string token: ""; modal: true; anchors.centerIn: Overlay.overlay
        title: "Dissolve folder"; standardButtons: Dialog.Yes | Dialog.No
        Label { width: 350; wrapMode: Text.Wrap; text: "Move the contents to the parent folder? No capsule is removed from HOST." }
        onAccepted: controller.dissolveFolder(token)
    }
    Dialog {
        id: moveDialog
        objectName: "moveToFolderDialog"
        property string token: ""
        modal: true
        anchors.centerIn: Overlay.overlay
        title: "Move to folder"
        standardButtons: Dialog.Ok | Dialog.Cancel
        // Size the dialog itself, then allow its control to fill the padded
        // content area. A fixed child width does not size a Quick Dialog.
        width: Math.min(root.width - 40, Math.max(500, implicitFooterWidth, implicitHeaderWidth))
        contentItem: ComboBox {
            id: moveFolderChoice
            objectName: "moveFolderChoice"
            model: controller.folderChoices
            textRole: "name"
            valueRole: "id"
            hoverEnabled: true
            Accessible.name: currentText
            contentItem: Label {
                id: moveFolderDisplay
                objectName: "moveFolderDisplay"
                text: moveFolderChoice.displayText
                font: moveFolderChoice.font
                color: moveFolderChoice.palette.buttonText
                leftPadding: 12
                rightPadding: 1
                verticalAlignment: Text.AlignVCenter
                elide: Text.ElideMiddle
            }
            BoundedToolTip { text: moveFolderChoice.currentText; visible: moveFolderChoice.hovered && moveFolderDisplay.truncated && !moveFolderChoice.popup.visible }
            delegate: ItemDelegate {
                id: moveFolderOption
                required property var model
                required property int index
                width: ListView.view ? ListView.view.width : moveFolderChoice.width
                text: model[moveFolderChoice.textRole]
                palette.text: moveFolderChoice.palette.text
                palette.highlightedText: moveFolderChoice.palette.highlightedText
                font.weight: moveFolderChoice.currentIndex === index ? Font.DemiBold : Font.Normal
                highlighted: moveFolderChoice.highlightedIndex === index
                hoverEnabled: true
                Accessible.name: text
                contentItem: Label {
                    id: moveFolderOptionDisplay
                    text: moveFolderOption.text
                    font: moveFolderOption.font
                    color: moveFolderOption.highlighted ? moveFolderOption.palette.highlightedText : moveFolderOption.palette.text
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideMiddle
                }
                BoundedToolTip { text: moveFolderOption.text; visible: moveFolderOption.hovered && moveFolderOptionDisplay.truncated }
            }
        }
        onAccepted: { if (token) controller.moveFolder(token,moveFolderChoice.currentValue); else controller.moveSelectionToFolder(moveFolderChoice.currentValue) }
    }
    Dialog {
        id: duplicateDialog; modal: true; anchors.centerIn: Overlay.overlay
        title: "Duplicate into current HOST"; standardButtons: Dialog.Ok | Dialog.Cancel
        ColumnLayout {
            Label { Layout.preferredWidth: 360; wrapMode: Text.Wrap; text: "Create independent capsule copies in this HOST? The verified file replaces the current HOST only after successful validation. Existing capsule data and passwords remain unchanged." }
            TextField { id: duplicatePassword; Layout.fillWidth: true; visible: controller.clipboardProtected; placeholderText: "Password for protected duplicates"; echoMode: TextInput.Password }
            TextField { id: duplicateConfirmation; Layout.fillWidth: true; visible: controller.clipboardProtected; placeholderText: "Repeat password"; echoMode: TextInput.Password }
        }
        onAccepted: { controller.duplicateInHost(duplicatePassword.text,duplicateConfirmation.text); duplicatePassword.clear(); duplicateConfirmation.clear() }
        onRejected: { duplicatePassword.clear(); duplicateConfirmation.clear() }
    }
    Dialog {
        id: layoutRebaseDialog
        objectName: "layoutRebaseDialog"
        title: "Reload HOST and keep draft?"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(440,root.width-40)
        standardButtons: Dialog.Yes | Dialog.No
        contentItem: Label {
            text: "Twisted Mirror will reload and validate the same capsule collection without discarding your unsaved layout. A subsequent Save Layout will replace the stored layout with your draft after a full verification. Continue?"
            wrapMode: Text.Wrap
        }
        onAccepted: controller.reloadAndKeepLayout()
    }

    Dialog {
        id: layoutLeaveDialog
        objectName: "layoutLeaveDialog"
        property string actionText: ""
        property bool allowSave: true
        title: "Unsaved TARGET layout"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(430,root.width-40)
        closePolicy: Popup.NoAutoClose
        contentItem: Label {
            text: "The current HOST contains unsaved TARGET layout edits. " +
                (layoutLeaveDialog.allowSave ? "Save them before you " : "Discard them to ") + layoutLeaveDialog.actionText + "?"
            wrapMode: Text.Wrap
        }
        footer: DialogButtonBox {
            Button { objectName: "layoutLeaveSave"; text: "Save"; visible: layoutLeaveDialog.allowSave; DialogButtonBox.buttonRole: DialogButtonBox.ActionRole; onClicked: { layoutLeaveDialog.close(); controller.resolveLayoutLeave("save") } }
            Button { objectName: "layoutLeaveDiscard"; text: "Discard"; DialogButtonBox.buttonRole: DialogButtonBox.ActionRole; onClicked: { layoutLeaveDialog.close(); controller.resolveLayoutLeave("discard") } }
            Button { objectName: "layoutLeaveCancel"; text: "Cancel"; DialogButtonBox.buttonRole: DialogButtonBox.ActionRole; onClicked: { layoutLeaveDialog.close(); controller.resolveLayoutLeave("cancel") } }
        }
        onRejected: controller.resolveLayoutLeave("cancel")
    }

    AppearanceDialog { id: appearanceDialog; objectName: "appearanceDialog"; appController: controller; anchors.centerIn: Overlay.overlay; onPreview: function(colors) { root.schemePreview = colors } }

    Dialog {
        id: toolbarOrderDialog
        objectName: "toolbarOrderDialog"
        title: "Toolbar order"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(540, root.width - 50)
        height: Math.min(610, root.height - 70)
        standardButtons: Dialog.Ok | Dialog.Cancel
        function loadOrder(order) {
            toolbarOrderModel.clear()
            for (var i = 0; i < order.length; i++) {
                for (var j = 0; j < toolbarButtonsModel.count; j++) {
                    var button = toolbarButtonsModel.get(j)
                    if (button.toolbarCommandId === order[i]) {
                        toolbarOrderModel.append({commandId: order[i], caption: button.text})
                        break
                    }
                }
            }
            toolbarOrderList.currentIndex = 0
            toolbarOrderList.positionViewAtBeginning()
        }
        function moveCurrent(delta) {
            var from = toolbarOrderList.currentIndex
            var to = from + delta
            if (from < 0 || to < 0 || to >= toolbarOrderModel.count)
                return
            toolbarOrderModel.move(from, to, 1)
            toolbarOrderList.currentIndex = to
            toolbarOrderList.positionViewAtIndex(to, ListView.Contain)
        }
        onOpened: {
            loadOrder(settingsDialog.toolbarOrderDraft)
            toolbarOrderList.forceActiveFocus()
        }
        onAccepted: {
            var order = []
            for (var i = 0; i < toolbarOrderModel.count; i++)
                order.push(toolbarOrderModel.get(i).commandId)
            settingsDialog.toolbarOrderDraft = order
        }
        contentItem: ColumnLayout {
            spacing: 8
            Label {
                Layout.fillWidth: true
                text: "Choose a command and move it up or down. Your changes apply when Settings is saved."
                wrapMode: Text.Wrap
                color: root.mutedColor
            }
            ListView {
                id: toolbarOrderList
                objectName: "toolbarOrderList"
                Layout.fillWidth: true
                Layout.fillHeight: true
                clip: true
                focus: true
                keyNavigationEnabled: true
                model: ListModel { id: toolbarOrderModel }
                ScrollBar.vertical: ScrollBar {}
                delegate: ItemDelegate {
                    required property int index
                    required property string caption
                    width: ListView.view.width
                    text: caption
                    highlighted: ListView.isCurrentItem
                    onClicked: toolbarOrderList.currentIndex = index
                    Accessible.name: caption
                }
            }
            RowLayout {
                Layout.fillWidth: true
                Button {
                    objectName: "toolbarMoveUp"
                    Layout.fillWidth: true
                    text: "Move up"
                    enabled: toolbarOrderList.currentIndex > 0
                    onClicked: toolbarOrderDialog.moveCurrent(-1)
                }
                Button {
                    objectName: "toolbarMoveDown"
                    Layout.fillWidth: true
                    text: "Move down"
                    enabled: toolbarOrderList.currentIndex >= 0 && toolbarOrderList.currentIndex < toolbarOrderModel.count - 1
                    onClicked: toolbarOrderDialog.moveCurrent(1)
                }
            }
            Button {
                objectName: "toolbarRestoreDefault"
                Layout.fillWidth: true
                text: "Restore default order"
                onClicked: toolbarOrderDialog.loadOrder(controller.defaultSettings.toolbar_order)
            }
        }
    }

    Dialog {
        id: settingsDialog
        objectName: "settingsDialog"
        title: "Settings"
        modal: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(720, root.width - 50)
        height: Math.min(740, root.height - 50)
        standardButtons: Dialog.Ok | Dialog.Cancel
        property var toolbarOrderDraft: []
        function loadFields(s) {
            toolbarOrderDraft = s.toolbar_order.slice()
            profileCombo.currentIndex = s.profile === "private_text" ? 1 : 0
            chunkCombo.currentIndex = s.chunk_text_bytes <= 262144 ? 0 : (s.chunk_text_bytes <= 524288 ? 1 : 2)
            compressionCombo.currentIndex = s.compression === "always" ? 1 : (s.compression === "never" ? 2 : 0)
            maxTargetSpin.value = s.max_target_mib
            verifyCheck.checked = s.verify_after_write
            encryptCheck.checked = s.encryption_enabled
            hideCheck.checked = s.hide_encrypted_details
            animationCombo.currentIndex = s.animation_style === "fade" ? 1 : (s.animation_style === "none" ? 2 : 0)
            durationSlider.value = s.animation_duration_ms
            masterSoundCheck.checked = s.master_sound_enabled
            crackSoundCheck.checked = s.crack_sound_enabled
            crackVolumeSlider.value = s.crack_volume
            whooshSoundCheck.checked = s.whoosh_sound_enabled
            whooshVolumeSlider.value = s.whoosh_volume
            targetButtonStyleCombo.currentIndex = s.target_button_style === "text" ? 1 : 0
            rightClickCooldownSpin.value = Math.round((s.right_click_cooldown_ms === undefined ? 500 : s.right_click_cooldown_ms) / 100)
            gradualRevealCheck.checked = s.gradual_reveal !== false
            gridRevealInterval.value = s.grid_reveal_interval_ms === undefined ? 500 : s.grid_reveal_interval_ms
            followRevealFoldersCheck.checked = s.follow_reveal_folders === undefined ? true : s.follow_reveal_folders === true
            focusedRevealCheck.checked = s.focused_revealing || false
            focusedRevealInterval.value = Math.round((s.focused_reveal_interval_ms || 0) / 1000)
            autoRevealCheck.checked = s.auto_reveal_unencrypted || false
            revealWithUnlocksCheck.checked = s.reveal_with_unlocks !== false
            randomAnimationCheck.checked = s.random_animation !== false
            embeddedOutputFolderField.text = s.embedded_output_folder || ""
            extractedOutputFolderField.text = s.extracted_output_folder || ""
            rewriteOriginalCheck.checked = s.rewrite_original_on_removal || false
            var shortcuts = s.shortcut_bindings || ({})
            shortcutSelectAll.text = shortcuts.select_all || ""
            shortcutDeselectAll.text = shortcuts.deselect_all || ""
            shortcutToggle.text = shortcuts.toggle_selection || ""
            shortcutFocus.text = shortcuts.focus_current || ""
            shortcutGrid.text = shortcuts.return_grid || ""
            shortcutPrevious.text = shortcuts.previous_target || ""
            shortcutNext.text = shortcuts.next_target || ""
            shortcutFirst.text = shortcuts.first_target || ""
            shortcutLast.text = shortcuts.last_target || ""
            shortcutPageUp.text = shortcuts.grid_page_up || ""
            shortcutPageDown.text = shortcuts.grid_page_down || ""
            shortcutReveal.text = shortcuts.reveal_hide || ""
            shortcutUnlock.text = shortcuts.unlock_panel || ""
            shortcutRevealAll.text = shortcuts.reveal_all || ""
            shortcutExtract.text = shortcuts.extract_selected || ""
            shortcutMetadata.text = shortcuts.locate_metadata || ""
            shortcutRemove.text = shortcuts.remove_selected || ""
            shortcut_move_later.text = shortcuts.move_later || ""
            shortcut_move_earlier.text = shortcuts.move_earlier || ""
            shortcut_dissolve_folder.text = shortcuts.dissolve_folder || ""
            shortcut_open_folder.text = shortcuts.open_folder || ""
            shortcut_rename_folder.text = shortcuts.rename_folder || ""
            shortcut_move_folder.text = shortcuts.move_folder || ""
            shortcut_parent_folder.text = shortcuts.parent_folder || ""
            shortcut_new_folder.text = shortcuts.new_folder || ""
            shortcut_layout_redo.text = shortcuts.layout_redo || ""
            shortcut_layout_save.text = shortcuts.layout_save || ""
            layoutSaveMode.currentIndex = s.layout_save_mode === "manual" ? 1 : (s.layout_save_mode === "auto" ? 2 : 0)
            layoutSaveDelay.value = Math.max(1,Math.round((s.layout_autosave_delay_ms || 10000)/1000))
            shortcut_layout_undo.text = shortcuts.layout_undo || ""
            shortcut_layout_paste.text = shortcuts.layout_paste || ""
            shortcut_layout_copy.text = shortcuts.layout_copy || ""
            shortcut_layout_cut.text = shortcuts.layout_cut || ""
        }
        onOpened: loadFields(controller.settings)
        onAccepted: {
            var chunks = [262144, 524288, 1048576]
            var compressions = ["auto", "always", "never"]
            var animations = ["crack", "fade", "none"]
            controller.saveSettings({
                "profile": profileCombo.currentIndex === 1 ? "private_text" : "standard_text",
                "chunk_text_bytes": chunks[chunkCombo.currentIndex],
                "compression": compressions[compressionCombo.currentIndex],
                "max_target_mib": maxTargetSpin.value,
                "verify_after_write": verifyCheck.checked,
                "encryption_enabled": encryptCheck.checked,
                "hide_encrypted_details": hideCheck.checked,
                "animation_style": animations[animationCombo.currentIndex],
                "animation_duration_ms": Math.round(durationSlider.value),
                "master_sound_enabled": masterSoundCheck.checked,
                "crack_sound_enabled": crackSoundCheck.checked,
                "crack_volume": Math.round(crackVolumeSlider.value),
                "whoosh_sound_enabled": whooshSoundCheck.checked,
                "whoosh_volume": Math.round(whooshVolumeSlider.value),
                "toolbar_order": settingsDialog.toolbarOrderDraft,
                "target_button_style": targetButtonStyleCombo.currentIndex === 1 ? "text" : "icons",
                "right_click_cooldown_ms": rightClickCooldownSpin.value * 100,
                "gradual_reveal": gradualRevealCheck.checked,
                "grid_reveal_interval_ms": gridRevealInterval.value,
                "follow_reveal_folders": followRevealFoldersCheck.checked,
                "layout_save_mode": ["smart","manual","auto"][layoutSaveMode.currentIndex],
                "layout_autosave_delay_ms": layoutSaveDelay.value*1000,
                "focused_revealing": focusedRevealCheck.checked,
                "focused_reveal_interval_ms": focusedRevealInterval.value * 1000,
                "auto_reveal_unencrypted": autoRevealCheck.checked,
                "reveal_with_unlocks": revealWithUnlocksCheck.checked,
                "random_animation": randomAnimationCheck.checked,
                "embedded_output_folder": embeddedOutputFolderField.text,
                "extracted_output_folder": extractedOutputFolderField.text,
                "rewrite_original_on_removal": rewriteOriginalCheck.checked,
                "shortcut_bindings": {
                    "select_all": shortcutSelectAll.text,
                    "deselect_all": shortcutDeselectAll.text,
                    "toggle_selection": shortcutToggle.text,
                    "focus_current": shortcutFocus.text,
                    "return_grid": shortcutGrid.text,
                    "previous_target": shortcutPrevious.text,
                    "next_target": shortcutNext.text,
                    "first_target": shortcutFirst.text,
                    "last_target": shortcutLast.text,
                    "grid_page_up": shortcutPageUp.text,
                    "grid_page_down": shortcutPageDown.text,
                    "reveal_hide": shortcutReveal.text,
                    "unlock_panel": shortcutUnlock.text,
                    "reveal_all": shortcutRevealAll.text,
                    "extract_selected": shortcutExtract.text,
                    "locate_metadata": shortcutMetadata.text,
                    "layout_cut": shortcut_layout_cut.text,
                    "layout_copy": shortcut_layout_copy.text,
                    "layout_paste": shortcut_layout_paste.text,
                    "layout_undo": shortcut_layout_undo.text,
                    "layout_redo": shortcut_layout_redo.text,
                    "layout_save": shortcut_layout_save.text,
                    "new_folder": shortcut_new_folder.text,
                    "parent_folder": shortcut_parent_folder.text,
                    "move_folder": shortcut_move_folder.text,
                    "rename_folder": shortcut_rename_folder.text,
                    "open_folder": shortcut_open_folder.text,
                    "dissolve_folder": shortcut_dissolve_folder.text,
                    "move_earlier": shortcut_move_earlier.text,
                    "move_later": shortcut_move_later.text,
                    "remove_selected": shortcutRemove.text
                },
                "theme": "dark"
            })
        }
        contentItem: ScrollView {
            clip: true
            contentWidth: availableWidth
            ColumnLayout {
                width: parent.width
                spacing: 13
                Label { text: "SETTINGS STORAGE"; color: root.accentColor; font.weight: Font.DemiBold }
                Label {
                    objectName: "settingsPathLabel"
                    Layout.fillWidth: true
                    text: controller.settingsPath
                    textFormat: Text.PlainText
                    wrapMode: Text.WrapAnywhere
                    color: root.mutedColor
                }
                Label {
                    objectName: "settingsImportStatusLabel"
                    Layout.fillWidth: true
                    visible: controller.settingsImportStatus.length > 0
                    text: controller.settingsImportStatus
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    color: root.mutedColor
                }
                Rectangle { Layout.fillWidth: true; height: 1; color: root.lineColor }
                Label { text: "APPEARANCE"; color: root.accentColor; font.weight: Font.DemiBold }
                Button { text: "Color Schemes…"; onClicked: appearanceDialog.open() }
                Label { text: "CAPSULE FORMAT"; color: root.accentColor; font.weight: Font.DemiBold }
                GridLayout {
                    Layout.fillWidth: true; columns: 2; columnSpacing: 16; rowSpacing: 9
                    Label { text: "Storage profile"; color: root.textColor }
                    ComboBox { id: profileCombo; Layout.fillWidth: true; model: ["Standard Text (PNG iTXt)", "Private Text Capsule (tmDc)"] }
                    Label { text: "Text chunk size"; color: root.textColor }
                    ComboBox { id: chunkCombo; Layout.fillWidth: true; model: ["256 KiB", "512 KiB", "1 MiB"] }
                    Label { text: "Target compression"; color: root.textColor }
                    ComboBox { id: compressionCombo; Layout.fillWidth: true; model: ["Automatic", "Always", "Never"] }
                    Label { text: "Target safety limit"; color: root.textColor }
                    RowLayout { Layout.fillWidth: true; SpinBox { id: maxTargetSpin; from: 16; to: 4096; editable: true; Layout.fillWidth: true } Label { text: "MiB"; color: root.mutedColor } }
                }
                CheckBox { id: verifyCheck; text: "Fully verify after every embed" }
                Rectangle { Layout.fillWidth: true; height: 1; color: root.lineColor }
                Label { text: "INTERFACE"; color: root.accentColor; font.weight: Font.DemiBold }
                Button { objectName: "editToolbarOrderButton"; text: "Toolbar order…"; onClicked: toolbarOrderDialog.open() }
                GridLayout {
                    Layout.fillWidth: true; columns: 2; columnSpacing: 16; rowSpacing: 9
                    Label { text: "TARGET actions"; color: root.textColor }
                    ComboBox { id: targetButtonStyleCombo; Layout.fillWidth: true; model: ["As icons", "As text buttons"] }
                }
                Label { Layout.fillWidth: true; leftPadding: 8; text: "Text labels shorten automatically as the TARGET pane narrows. Navigation remains arrow-based."; wrapMode: Text.Wrap; color: root.mutedColor; font.pixelSize: 10 }
                RowLayout {
                    Layout.fillWidth: true
                    Label { Layout.fillWidth: true; text: "Right-click cooldown after returning to Grid"; wrapMode: Text.Wrap; color: root.textColor }
                    SpinBox {
                        id: rightClickCooldownSpin
                        objectName: "rightClickCooldownSpin"
                        from: 0; to: 100; stepSize: 1; editable: true
                        value: 5
                        readonly property int factor: 10
                        validator: DoubleValidator {
                            bottom: rightClickCooldownSpin.from / rightClickCooldownSpin.factor
                            top: rightClickCooldownSpin.to / rightClickCooldownSpin.factor
                            notation: DoubleValidator.StandardNotation
                            decimals: 1
                            locale: rightClickCooldownSpin.locale.name
                        }
                        textFromValue: function(value, locale) {
                            return Number(value / rightClickCooldownSpin.factor).toLocaleString(locale, "f", 1)
                        }
                        valueFromText: function(text, locale) {
                            if (rightClickCooldownSpin.contentItem && !rightClickCooldownSpin.contentItem.acceptableInput)
                                return rightClickCooldownSpin.value
                            try {
                                var parsed = Number.fromLocaleString(locale, text)
                                return isFinite(parsed) ? Math.round(parsed * rightClickCooldownSpin.factor) : rightClickCooldownSpin.value
                            } catch (error) {
                                return rightClickCooldownSpin.value
                            }
                        }
                        ToolTip.visible: hovered
                        ToolTip.text: "Delay before another TARGET right click after closing Focus or an image viewer by right-clicking. 0 disables the delay only; the original gesture is still consumed. Applies to subsequent returns."
                        Accessible.name: "Right-click cooldown after returning to Grid, in seconds"
                    }
                    Label { text: "seconds"; color: root.mutedColor }
                }
                CheckBox {
                    id: gradualRevealCheck
                    objectName: "gradualRevealCheck"
                    text: "Gradual Reveal in Grid"
                    ToolTip.visible: hovered
                    ToolTip.text: "Reveal selected capsules one at a time in Grid, with scrolling, animation, and sound"
                }
                RowLayout {
                    Layout.fillWidth: true
                    Label { Layout.fillWidth: true; leftPadding: 24; text: "Time between Grid reveals"; color: root.mutedColor }
                    SpinBox {
                        id: gridRevealInterval
                        objectName: "gridRevealInterval"
                        // Store exact milliseconds. Arrows step by 0.1 s,
                        // but preserve finer intervals already saved in older
                        // settings files or entered directly.
                        from: 0; to: 60000; stepSize: 100; editable: true
                        value: 500
                        enabled: gradualRevealCheck.checked
                        validator: DoubleValidator {
                            bottom: gridRevealInterval.from / 1000
                            top: gridRevealInterval.to / 1000
                            notation: DoubleValidator.StandardNotation
                            decimals: 3
                            locale: gridRevealInterval.locale.name
                        }
                        textFromValue: function(value, locale) {
                            var digits = value % 100 === 0 ? 1 : (value % 10 === 0 ? 2 : 3)
                            return Number(value / 1000).toLocaleString(locale, "f", digits)
                        }
                        valueFromText: function(text, locale) {
                            if (gridRevealInterval.contentItem && !gridRevealInterval.contentItem.acceptableInput)
                                return gridRevealInterval.value
                            try {
                                var parsed = Number.fromLocaleString(locale, text)
                                return isFinite(parsed) ? Math.round(parsed * 1000) : gridRevealInterval.value
                            } catch (error) {
                                return gridRevealInterval.value
                            }
                        }
                        ToolTip.visible: hovered
                        ToolTip.text: "Pause between Grid reveals, in seconds (0.1-second steps)"
                        Accessible.name: "Time between Grid reveals, in seconds"
                    }
                    Label { text: "seconds"; color: root.mutedColor }
                }
                CheckBox {
                    id: followRevealFoldersCheck
                    objectName: "followRevealFoldersCheck"
                    Layout.fillWidth: true
                    text: "Follow in/out of folders in Grid view during revealing"
                    enabled: gradualRevealCheck.checked
                    ToolTip.visible: hovered
                    ToolTip.text: "During gradual Grid reveal, visit each revealed capsule’s containing folder. Otherwise stay in the current folder."
                }
                CheckBox {
                    id: focusedRevealCheck
                    text: "Focused Revealing"
                    ToolTip.visible: hovered
                    ToolTip.text: "When not revealing in Grid, focus each selected image and advance after a countdown"
                }
                RowLayout {
                    Layout.fillWidth: true
                    Label { Layout.fillWidth: true; leftPadding: 24; text: "Time between focused reveals"; color: root.mutedColor }
                    SpinBox { id: focusedRevealInterval; from: 0; to: 60; editable: true; enabled: focusedRevealCheck.checked; ToolTip.visible: hovered; ToolTip.text: "Viewing time before advancing to the next focused image" }
                    Label { text: "seconds"; color: root.mutedColor }
                }
                Rectangle { Layout.fillWidth: true; height: 1; color: root.lineColor }
                Label { text: "TARGET LAYOUT"; color: root.accentColor; font.weight: Font.DemiBold }
                RowLayout {
                    Layout.fillWidth: true
                    Label { text: "Layout saving"; color: root.textColor }
                    ComboBox { id: layoutSaveMode; objectName: "layoutSaveMode"; Layout.fillWidth: true; model: ["Smart (small or fast MKV)", "Manual (Save Layout)", "Automatic after inactivity"] }
                }
                RowLayout {
                    Layout.fillWidth: true
                    Label { Layout.fillWidth: true; text: "Autosave idle delay"; color: root.mutedColor }
                    SpinBox { id: layoutSaveDelay; objectName: "layoutSaveDelay"; from: 1; to: 60; editable: true; enabled: layoutSaveMode.currentIndex!==1 }
                    Label { text: "seconds"; color: root.mutedColor }
                }
                Label { Layout.fillWidth: true; text: "Edits take effect immediately. Smart saves small or initialized fast MKV hosts automatically; use Save Layout for large hosts needing a full rewrite."; wrapMode: Text.Wrap; color: root.mutedColor; font.pixelSize: 10 }
                Rectangle { Layout.fillWidth: true; height: 1; color: root.lineColor }
                Label { text: "OUTPUT"; color: root.accentColor; font.weight: Font.DemiBold }
                GridLayout {
                    Layout.fillWidth: true
                    columns: 4
                    columnSpacing: 8
                    rowSpacing: 8
                    Label { text: "Embedded"; color: root.textColor }
                    TextField { id: embeddedOutputFolderField; Layout.fillWidth: true; placeholderText: "Blank: ask when embedding or saving removal results" }
                    Button { text: "Browse"; ToolTip.visible: hovered; ToolTip.text: "Choose the default folder for embedded and removal outputs"; onClicked: embeddedSettingsFolderDialog.open() }
                    Button { text: "Clear"; ToolTip.visible: hovered; ToolTip.text: "Ask for an embedded-output destination on each job"; onClicked: embeddedOutputFolderField.text = "" }
                    Label { text: "Extracted"; color: root.textColor }
                    TextField { id: extractedOutputFolderField; Layout.fillWidth: true; placeholderText: "Blank: ask for an extraction destination" }
                    Button { text: "Browse"; ToolTip.visible: hovered; ToolTip.text: "Choose the default extraction folder"; onClicked: extractedSettingsFolderDialog.open() }
                    Button { text: "Clear"; ToolTip.visible: hovered; ToolTip.text: "Ask for an extraction destination on each job"; onClicked: extractedOutputFolderField.text = "" }
                }
                CheckBox { id: rewriteOriginalCheck; text: "Rewrite original on removal" }
                Label { Layout.fillWidth: true; leftPadding: 8; text: "When enabled, Remove and Remove All atomically replace the loaded host in place. Remaining capsules are preserved."; wrapMode: Text.Wrap; color: root.mutedColor; font.pixelSize: 10 }
                Rectangle { Layout.fillWidth: true; height: 1; color: root.lineColor }
                Label { text: "PRIVACY"; color: root.accentColor; font.weight: Font.DemiBold }
                CheckBox { id: encryptCheck; text: "Encrypt new capsules with a password"; ToolTip.visible: hovered; ToolTip.text: "Show password assignment controls for pending targets; targets without passwords remain unencrypted" }
                CheckBox { id: hideCheck; text: "Hide target details in encrypted manifests"; enabled: encryptCheck.checked; ToolTip.visible: hovered; ToolTip.text: "Keep filenames and media details inside encrypted data when protection is used" }
                CheckBox { id: autoRevealCheck; text: "Open target(s) revealed"; ToolTip.visible: hovered; ToolTip.text: "Automatically decode every unencrypted capsule after host inspection" }
                CheckBox {
                    id: revealWithUnlocksCheck
                    objectName: "revealWithUnlocksCheck"
                    text: "Reveal with unlocks"
                    ToolTip.visible: hovered
                    ToolTip.text: "Automatically reveal newly unlocked capsules using the configured Grid or Focus reveal settings. Unlocks required for extraction do not start a separate reveal."
                }
                Rectangle { Layout.fillWidth: true; height: 1; color: root.lineColor }
                Label { text: "REVEAL EFFECT"; color: root.accentColor; font.weight: Font.DemiBold }
                GridLayout {
                    Layout.fillWidth: true; columns: 2; columnSpacing: 16; rowSpacing: 9
                    Label { text: "Animation"; color: root.textColor }
                    ComboBox { id: animationCombo; Layout.fillWidth: true; model: ["Glass crack", "Fade", "None"] }
                    Label { text: "Effect time"; color: root.textColor }
                    RowLayout { Layout.fillWidth: true; Slider { id: durationSlider; from: 0; to: 3000; stepSize: 50; Layout.fillWidth: true } Label { width: 62; text: Math.round(durationSlider.value) + " ms"; color: root.mutedColor } }
                }
                CheckBox { id: masterSoundCheck; text: "Enable reveal sounds" }
                CheckBox { id: randomAnimationCheck; text: "Random animation for each capsule reveal"; enabled: animationCombo.currentIndex !== 2; ToolTip.visible: hovered; ToolTip.text: "Randomly choose Fade or Glass crack for every revealed capsule" }
                GridLayout {
                    Layout.fillWidth: true; columns: 3; columnSpacing: 12
                    CheckBox { id: crackSoundCheck; text: "Glass-crack"; enabled: masterSoundCheck.checked }
                    Slider { id: crackVolumeSlider; from: 0; to: 100; stepSize: 1; Layout.fillWidth: true; enabled: masterSoundCheck.checked && crackSoundCheck.checked }
                    Label { text: Math.round(crackVolumeSlider.value) + "%"; color: root.mutedColor }
                    CheckBox { id: whooshSoundCheck; text: "Whoosh"; enabled: masterSoundCheck.checked }
                    Slider { id: whooshVolumeSlider; from: 0; to: 100; stepSize: 1; Layout.fillWidth: true; enabled: masterSoundCheck.checked && whooshSoundCheck.checked }
                    Label { text: Math.round(whooshVolumeSlider.value) + "%"; color: root.mutedColor }
                }
                Rectangle { Layout.fillWidth: true; height: 1; color: root.lineColor }
                Label { text: "SHORTCUTS"; color: root.accentColor; font.weight: Font.DemiBold }
                Label { Layout.fillWidth: true; text: "Use Qt portable key names such as Ctrl+R, Shift+Space, Return, Left, or PgDown. Leave a field blank to disable it."; wrapMode: Text.Wrap; color: root.mutedColor; font.pixelSize: 10 }
                GridLayout {
                    Layout.fillWidth: true; columns: 4; columnSpacing: 10; rowSpacing: 6
                    Label { text: "Select all" } TextField { id: shortcutSelectAll; Layout.fillWidth: true }
                    Label { text: "Deselect all" } TextField { id: shortcutDeselectAll; Layout.fillWidth: true }
                    Label { text: "Toggle selection" } TextField { id: shortcutToggle; Layout.fillWidth: true }
                    Label { text: "Focus current" } TextField { id: shortcutFocus; Layout.fillWidth: true }
                    Label { text: "Return to Grid" } TextField { id: shortcutGrid; Layout.fillWidth: true }
                    Label { text: "Previous" } TextField { id: shortcutPrevious; Layout.fillWidth: true }
                    Label { text: "Next" } TextField { id: shortcutNext; Layout.fillWidth: true }
                    Label { text: "First" } TextField { id: shortcutFirst; Layout.fillWidth: true }
                    Label { text: "Last" } TextField { id: shortcutLast; Layout.fillWidth: true }
                    Label { text: "Grid page up" } TextField { id: shortcutPageUp; Layout.fillWidth: true }
                    Label { text: "Grid page down" } TextField { id: shortcutPageDown; Layout.fillWidth: true }
                    Label { text: "Reveal / Hide" } TextField { id: shortcutReveal; Layout.fillWidth: true }
                    Label { text: "Lock panel" } TextField { id: shortcutUnlock; Layout.fillWidth: true }
                    Label { text: "Reveal All" } TextField { id: shortcutRevealAll; Layout.fillWidth: true }
                    Label { text: "Extract selected" } TextField { id: shortcutExtract; Layout.fillWidth: true }
                    Label { text: "Locate metadata" } TextField { id: shortcutMetadata; Layout.fillWidth: true }
                    Label { text: "Cut" } TextField { id: shortcut_layout_cut; Layout.fillWidth: true }
                    Label { text: "Copy" } TextField { id: shortcut_layout_copy; Layout.fillWidth: true }
                    Label { text: "Paste" } TextField { id: shortcut_layout_paste; Layout.fillWidth: true }
                    Label { text: "Undo organization" } TextField { id: shortcut_layout_undo; Layout.fillWidth: true }
                    Label { text: "Redo organization" } TextField { id: shortcut_layout_redo; Layout.fillWidth: true }
                    Label { text: "Save TARGET layout" } TextField { id: shortcut_layout_save; Layout.fillWidth: true }
                    Label { text: "New folder" } TextField { id: shortcut_new_folder; Layout.fillWidth: true }
                    Label { text: "Parent folder" } TextField { id: shortcut_parent_folder; Layout.fillWidth: true }
                    Label { text: "Move to folder" } TextField { id: shortcut_move_folder; Layout.fillWidth: true }
                    Label { text: "Rename folder" } TextField { id: shortcut_rename_folder; Layout.fillWidth: true }
                    Label { text: "Open selected folder" } TextField { id: shortcut_open_folder; Layout.fillWidth: true }
                    Label { text: "Dissolve folder" } TextField { id: shortcut_dissolve_folder; Layout.fillWidth: true }
                    Label { text: "Move earlier" } TextField { id: shortcut_move_earlier; Layout.fillWidth: true }
                    Label { text: "Move later" } TextField { id: shortcut_move_later; Layout.fillWidth: true }
                    Label { text: "Remove selected" } TextField { id: shortcutRemove; Layout.fillWidth: true }
                    Item { Layout.fillWidth: true }
                }
                Button {
                    Layout.alignment: Qt.AlignRight
                    text: "Load defaults"
                    ToolTip.visible: hovered
                    ToolTip.text: "Fill this dialog with the recommended 1.7 settings; press OK to save"
                    onClicked: settingsDialog.loadFields(controller.defaultSettings)
                }
            }
        }
    }

    Dialog {
        id: noticeDialog
        property string messageText: ""
        modal: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(580, root.width - 50)
        standardButtons: Dialog.Ok
        Shortcut { sequence: "Return"; enabled: noticeDialog.opened; onActivated: noticeDialog.accept() }
        Shortcut { sequence: "Enter"; enabled: noticeDialog.opened; onActivated: noticeDialog.accept() }
        contentItem: TextArea { text: noticeDialog.messageText; readOnly: true; selectByMouse: true; wrapMode: TextEdit.Wrap; color: root.textColor; background: Rectangle { color: "transparent" } }
    }

    Window {
        id: focusWindow
        objectName: "focusWindow"
        property int viewGeneration: 0
        onVisibleChanged: {
            viewGeneration += 1
            if (!visible) {
                controller.cancelViewerNavigationReveal()
                root.retireFocusRight("legacy")
            }
        }
        width: 1050; height: 760; minimumWidth: 500; minimumHeight: 400
        title: controller.targetTitle + " — Twisted Mirror Viewer"
        color: "#0d1015"
        Image { id: focusImage; anchors.fill: parent; anchors.margins: 18; source: focusWindow.visible && controller.currentTargetKind === "image" ? controller.targetViewerSource : ""; fillMode: Image.PreserveAspectFit; smooth: true; mipmap: true; cache: false }
        Label { objectName: "legacyFocusLoading"; anchors.centerIn: parent
            visible: controller.focusNavigationPending
            text: "Revealing…"; color: root.mutedColor }
        Label { anchors.centerIn: parent; visible: !controller.focusNavigationPending && focusImage.status === Image.Error; text: "Preview unavailable · try Open externally (↗)"; color: root.mutedColor }
        MouseArea {
            anchors.fill: parent
            z: 100
            acceptedButtons: Qt.RightButton
            preventStealing: true
            propagateComposedEvents: false
            property bool armed: false
            property point pressPosition: Qt.point(0,0)
            onPressed: function(mouse) {
                mouse.accepted = true
                armed = true
                root.focusRightOwner = "legacy"
                pressPosition = Qt.point(mouse.x, mouse.y)
            }
            onPositionChanged: function(mouse) {
                if (Math.abs(mouse.x - pressPosition.x) > 8 || Math.abs(mouse.y - pressPosition.y) > 8)
                    armed = false
            }
            onCanceled: {
                armed = false
                root.retireFocusRight("legacy")
            }
            onReleased: function(mouse) {
                mouse.accepted = true
                var complete = armed && Math.abs(mouse.x - pressPosition.x) <= 8 && Math.abs(mouse.y - pressPosition.y) <= 8
                armed = false
                if (complete) {
                    var generation = focusWindow.viewGeneration
                    root.beginRightReturn()
                    Qt.callLater(function() {
                        try {
                            if (focusWindow.visible && focusWindow.viewGeneration === generation) {
                                controller.showTargetGrid()
                                focusWindow.close()
                            }
                        } finally { root.commitRightReturn() }
                    })
                } else if (root.focusRightOwner === "legacy")
                    root.focusRightOwner = ""
            }
        }
        Shortcut { sequence: controller.shortcut("previous_target"); enabled: controller.targetNavigationAllowed; onActivated: controller.viewerPrevious() }
        Shortcut { sequence: controller.shortcut("next_target"); enabled: controller.targetNavigationAllowed; onActivated: controller.viewerNext() }
        RowLayout {
            anchors.left: parent.left; anchors.right: parent.right; anchors.bottom: parent.bottom; anchors.margins: 18
            Button { objectName: "legacyPreviousTargetButton"; text: "‹"; enabled: controller.targetNavigationAllowed && (controller.canNavigateViewer || controller.canNavigateTarget); ToolTip.visible: hovered; ToolTip.text: "Previous image"; onClicked: controller.viewerPrevious() }
            Item { Layout.fillWidth: true }
            Label { text: controller.viewerPosition; color: root.mutedColor }
            Item { Layout.fillWidth: true }
            Button { text: "↗"; ToolTip.visible: hovered; ToolTip.text: "Open in the default image application"; onClicked: controller.openCurrentExternal() }
            Button { objectName: "legacyNextTargetButton"; text: "›"; enabled: controller.targetNavigationAllowed && (controller.canNavigateViewer || controller.canNavigateTarget); ToolTip.visible: hovered; ToolTip.text: "Next image"; onClicked: controller.viewerNext() }
        }
    }

    Window {
        id: independentImage
        objectName: "independentImage"
        property int viewGeneration: 0
        onVisibleChanged: {
            viewGeneration += 1
            if (!visible) root.retireFocusRight("independent")
        }
        property url sourceUrl: ""
        property string displayName: "Image"
        width: 1050; height: 760; minimumWidth: 500; minimumHeight: 400
        title: displayName + " · Twisted Mirror Viewer"; color: "#0d1015"
        onClosing: sourceUrl = ""
        Image { anchors.fill: parent; anchors.margins: 15; source: independentImage.sourceUrl; cache: false; fillMode: Image.PreserveAspectFit }
        ToolButton { anchors.right: parent.right; anchors.bottom: parent.bottom; text: "↗"; onClicked: controller.openExternalCopy(independentImage.sourceUrl) }
        MouseArea {
            anchors.fill: parent
            z: 100
            acceptedButtons: Qt.RightButton
            preventStealing: true
            propagateComposedEvents: false
            property bool armed: false
            property point pressPosition: Qt.point(0,0)
            onPressed: function(mouse) {
                mouse.accepted = true
                armed = true
                root.focusRightOwner = "independent"
                pressPosition = Qt.point(mouse.x, mouse.y)
            }
            onPositionChanged: function(mouse) {
                if (Math.abs(mouse.x - pressPosition.x) > 8 || Math.abs(mouse.y - pressPosition.y) > 8)
                    armed = false
            }
            onCanceled: {
                armed = false
                root.retireFocusRight("independent")
            }
            onReleased: function(mouse) {
                mouse.accepted = true
                var complete = armed && Math.abs(mouse.x - pressPosition.x) <= 8 && Math.abs(mouse.y - pressPosition.y) <= 8
                armed = false
                if (complete) {
                    var generation = independentImage.viewGeneration
                    root.beginRightReturn()
                    Qt.callLater(function() {
                        try {
                            if (independentImage.visible && independentImage.viewGeneration === generation)
                                independentImage.close()
                        } finally { root.commitRightReturn() }
                    })
                } else if (root.focusRightOwner === "independent")
                    root.focusRightOwner = ""
            }
        }
    }

    DocumentViewer {
        id: documentWindow
        documentController: mediaController
        appController: controller
    }

    AudioViewer {
        id: audioWindow
        appController: controller
        documentController: mediaController
    }

    PdfViewer {
        id: pdfWindow
        documentController: mediaController
        appController: controller
    }

    VideoViewer {
        id: videoWindow
        appController: controller
        documentController: mediaController
    }

    MetadataWindow { id: metadataWindow; editor: metadataController; appController: controller; modality: Qt.ApplicationModal }

    Connections {
        target: controller
        function onMessageRequested(title, message) { noticeDialog.title = title; noticeDialog.messageText = message; noticeDialog.open() }
        function onLayoutLeaveRequested(action, allowSave) { layoutLeaveDialog.actionText=action; layoutLeaveDialog.allowSave=allowSave; layoutLeaveDialog.open() }
        function onLayoutCloseApproved() { root.layoutCloseApproved=true; root.close() }
        function onMetadataOpenRequested(url, chunkIndex) { metadataWindow.openFor(url,chunkIndex) }
        function onPopoutRequested(url, kind, name) { root.openIndependentViewer(url,kind,name) }
        function onPreviewInvalidated(url) {
            if (audioWindow.sourceUrl.toString() === url) audioWindow.close()
            if (videoWindow.sourceUrl.toString() === url) videoWindow.close()
            if (pdfWindow.sourceUrl.toString() === url) pdfWindow.close()
            if (independentImage.sourceUrl.toString() === url) independentImage.close()
            if (mediaController.sourceUrl === url) documentWindow.invalidate()
            if (focusWindow.visible && controller.targetViewerSource === url) focusWindow.close()
        }
        function onOperationCompleted(title, message) { noticeDialog.title = title; noticeDialog.messageText = message; noticeDialog.open() }
        function onRevealItemPresented(index, effect, volumeScale, inGrid) {
            if (inGrid) {
                targetPane.presentGridReveal(index, effect)
                root.playRevealSound(effect, volumeScale)
            } else {
                root.playReveal(effect, volumeScale)
            }
        }
        function onRevealSequenceChanged() {
            if (root.pendingContextOpen === "internal")
                Qt.callLater(root.openCurrentFocus)
            else if (root.pendingContextOpen === "external")
                Qt.callLater(controller.openCurrentExternal)
            else if (root.pendingContextOpen === "selection") {
                if (controller.startSelectedViewer(root.contextActionIndex))
                    Qt.callLater(root.openCurrentFocus)
            }
            root.pendingContextOpen = ""
        }
        function onStateChanged() {
            if (focusWindow.visible && !controller.focusNavigationPending &&
                (controller.currentTargetKind !== "image" || !controller.targetViewerSource))
                focusWindow.close()
            if (!root.revealPanelOpen || controller.operationActive)
                return
            var ready = root.pendingExtractScope === "all"
                ? controller.lockedCapsuleCount === 0
                : (root.pendingExtractScope === "selected"
                    ? controller.capsuleIdsAccessible(root.pendingExtractIds)
                    : false)
            if (!ready || !root.pendingExtractScope.length)
                return
            var shouldExtract = root.pendingExtractScope.length > 0
            root.closeRevealPanel(false)
            if (shouldExtract)
                root.continueExtract()
        }
    }
}
