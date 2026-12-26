import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Dialog {
    id: editor
    required property var appController
    property var draft: ({})
    property string role: "selection"
    property color picked: "#8da7ff"
    property bool syncing: false
    property bool linkSelection: true
    signal preview(var colors)
    title: "Appearance · Color Schemes"
    modal: true
    standardButtons: Dialog.Ok | Dialog.Cancel
    width: 580
    height: 610

    readonly property var roles: [
        {key:"background", label:"Window background"}, {key:"panel", label:"Panel"},
        {key:"raised", label:"Raised panel"}, {key:"line", label:"Borders"},
        {key:"text", label:"Text"}, {key:"muted", label:"Muted text"},
        {key:"accent", label:"General accent"}, {key:"selection", label:"Selection border"},
        {key:"check", label:"Selection checkmark"}
    ]

    // Keep the original three accent-only presets and their indices.
    // The remaining presets replace every appearance role as one draft.
    readonly property var colorPresets: [
        {name:"Presets…", colors:{}},
        {name:"Coral", colors:{accent:"#ff6d75", selection:"#ff6d75", check:"#ff6d75"}},
        {name:"Jade", colors:{accent:"#5cc9a5", selection:"#5cc9a5", check:"#5cc9a5"}},
        {name:"Parchment", colors:{accent:"#d4ad6d", selection:"#d4ad6d", check:"#d4ad6d"}},
        {name:"Midnight", colors:{
            background:"#0b1220", panel:"#132139", raised:"#1b2d48",
            line:"#3a5275", text:"#e8f0ff", muted:"#a4b8d3",
            accent:"#72b7ff", selection:"#72b7ff", check:"#72b7ff"}},
        {name:"Amethyst", colors:{
            background:"#150e21", panel:"#21172e", raised:"#30223e",
            line:"#56436a", text:"#f3eaff", muted:"#bda9d5",
            accent:"#c9a6ff", selection:"#c9a6ff", check:"#c9a6ff"}},
        {name:"Ember", colors:{
            background:"#1a100d", panel:"#271a15", raised:"#36251d",
            line:"#644332", text:"#fff0e3", muted:"#c9ab96",
            accent:"#ffaa70", selection:"#ffaa70", check:"#ffaa70"}},
        {name:"Evergreen", colors:{
            background:"#0d1814", panel:"#17271f", raised:"#24382f",
            line:"#425c4d", text:"#eaf6ec", muted:"#a7c4af",
            accent:"#acde87", selection:"#acde87", check:"#acde87"}},
        {name:"Glacier", colors:{
            background:"#0e1a20", panel:"#182831", raised:"#233944",
            line:"#486574", text:"#e5f8fc", muted:"#a4c3cf",
            accent:"#75dde9", selection:"#75dde9", check:"#75dde9"}},
        {name:"Bordeaux", colors:{
            background:"#1e0f17", panel:"#2d1722", raised:"#3c2230",
            line:"#6a4053", text:"#fdecf1", muted:"#cda4af",
            accent:"#f89ab4", selection:"#f89ab4", check:"#f89ab4"}},
        {name:"Obsidian", colors:{
            background:"#090909", panel:"#131313", raised:"#222222",
            line:"#646464", text:"#f5f5f5", muted:"#c0c0c0",
            accent:"#e7e7e7", selection:"#e7e7e7", check:"#e7e7e7"}}
    ]

    function asHex(c) {
        function h(v) { return Math.round(v*255).toString(16).padStart(2,"0") }
        return "#" + h(c.r) + h(c.g) + h(c.b)
    }
    function syncFields(c) {
        syncing = true
        picked = c
        hexInput.text = asHex(c)
        rSpin.value = Math.round(c.r*255); gSpin.value = Math.round(c.g*255); bSpin.value = Math.round(c.b*255)
        if (c.hsvHue >= 0) hSpin.value = Math.round(c.hsvHue*359)
        sSpin.value = Math.round(c.hsvSaturation*100)
        vSpin.value = Math.round(c.hsvValue*100)
        syncing = false
    }
    function changeColor(c) {
        if (syncing) return
        var next = Object.assign({},draft)
        next[role] = asHex(c)
        if (linkSelection && (role === "selection" || role === "check")) {
            next.selection = asHex(c); next.check = asHex(c)
        }
        draft = next
        syncFields(c)
        preview(draft)
    }
    function setHSV(h,s,v) { changeColor(Qt.hsva(h/359,s/100,v/100,1)) }
    function setRGB() { changeColor(Qt.rgba(rSpin.value/255,gSpin.value/255,bSpin.value/255,1)) }
    function resetColors(preset) {
        var next = Object.assign({},appController.defaultSettings.appearance_colors)
        if (preset > 0 && preset < colorPresets.length)
            next = Object.assign(next,colorPresets[preset].colors)
        draft=next
        syncFields(Qt.color(draft[role]))
        preview(draft)
    }
    function luminance(c) {
        function f(x) { return x<=0.04045 ? x/12.92 : Math.pow((x+0.055)/1.055,2.4) }
        return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b)
    }
    function contrast(a,b) { var x=luminance(Qt.color(a)); var y=luminance(Qt.color(b)); return (Math.max(x,y)+.05)/(Math.min(x,y)+.05) }

    onOpened: {
        draft = Object.assign({},appController.settings.appearance_colors)
        linkSelection = draft.selection === draft.check
        roleCombo.currentIndex = 7; role = "selection"
        syncFields(Qt.color(draft[role]))
        preview(draft)
    }
    onAccepted: { appController.saveSettings({"appearance_colors":draft}); preview({}) }
    onRejected: preview({})

    contentItem: ColumnLayout {
        spacing: 10
        RowLayout {
            Label { text: "Customize" }
            ComboBox { id: roleCombo; Layout.fillWidth: true; model: editor.roles; textRole: "label"; valueRole: "key"
                onActivated: { editor.role=currentValue; editor.syncFields(Qt.color(editor.draft[editor.role])) } }
            ComboBox {
                objectName: "appearancePresetCombo"
                model: editor.colorPresets
                textRole: "name"
                onActivated: { if (currentIndex>0) editor.resetColors(currentIndex); currentIndex=0 }
            }
        }
        CheckBox { text: "Link selection border and checkmark"; checked: editor.linkSelection
            onToggled: { editor.linkSelection=checked; if (checked) { var next=Object.assign({},editor.draft); next.check=next.selection; editor.draft=next; editor.syncFields(Qt.color(next[editor.role])); editor.preview(next) } } }
        RowLayout {
            Layout.fillWidth: true
            Layout.preferredHeight: 200
            Rectangle {
                id: sv; Layout.fillWidth: true; Layout.fillHeight: true
                color: Qt.hsva(hSpin.value/359,1,1,1)
                Rectangle { anchors.fill: parent; gradient: Gradient { orientation: Gradient.Horizontal; GradientStop { position:0; color:"white" } GradientStop { position:1; color:"transparent" } } }
                Rectangle { anchors.fill: parent; gradient: Gradient { GradientStop { position:0; color:"transparent" } GradientStop { position:1; color:"black" } } }
                Rectangle { width:14; height:14; radius:7; color:"transparent"; border.color:"white"; border.width:2
                    x: Math.max(0,Math.min(sv.width-width,sv.width*sSpin.value/100-width/2))
                    y: Math.max(0,Math.min(sv.height-height,sv.height*(1-vSpin.value/100)-height/2)) }
                MouseArea {
                    anchors.fill: parent
                    function choose(mx,my) { editor.setHSV(hSpin.value, Math.round(100*Math.max(0,Math.min(1,mx/width))),Math.round(100*(1-Math.max(0,Math.min(1,my/height))))) }
                    onPressed: function(mouse){ choose(mouse.x,mouse.y) }
                    onPositionChanged: function(mouse){ if(pressed) choose(mouse.x,mouse.y) }
                }
            }
            Rectangle {
                id: hue; Layout.preferredWidth: 32; Layout.fillHeight: true
                gradient: Gradient {
                    GradientStop { position:0; color:"#ff0000" } GradientStop { position:1/6; color:"#ffff00" } GradientStop { position:2/6; color:"#00ff00" } GradientStop { position:3/6; color:"#00ffff" } GradientStop { position:4/6; color:"#0000ff" } GradientStop { position:5/6; color:"#ff00ff" } GradientStop { position:1; color:"#ff0000" }
                }
                Rectangle { width:parent.width; height:5; color:"white"; border.color:"black"; y:Math.max(0,Math.min(parent.height-height,parent.height*hSpin.value/359-height/2)) }
                MouseArea { anchors.fill:parent
                    function choose(my) { editor.setHSV(Math.round(359*Math.max(0,Math.min(1,my/height))),sSpin.value,vSpin.value) }
                    onPressed:function(mouse){choose(mouse.y)}
                    onPositionChanged:function(mouse){if(pressed)choose(mouse.y)}
                }
            }
            Rectangle { Layout.preferredWidth: 70; Layout.fillHeight: true; color: editor.picked; border.color: "#777" }
        }
        RowLayout {
            Label { text:"HEX" }
            TextField { id:hexInput; Layout.fillWidth:true; validator:RegularExpressionValidator { regularExpression:/^#[0-9a-fA-F]{6}$/ } onEditingFinished: if (acceptableInput) editor.changeColor(Qt.color(text)) }
            Button { text:"Reset"; onClicked:editor.resetColors(0) }
        }
        GridLayout {
            columns: 6
            Label { text:"R" } SpinBox { id:rSpin; from:0; to:255; editable:true; onValueModified:editor.setRGB() }
            Label { text:"G" } SpinBox { id:gSpin; from:0; to:255; editable:true; onValueModified:editor.setRGB() }
            Label { text:"B" } SpinBox { id:bSpin; from:0; to:255; editable:true; onValueModified:editor.setRGB() }
            Label { text:"H°" } SpinBox { id:hSpin; from:0; to:359; editable:true; onValueModified:editor.setHSV(value,sSpin.value,vSpin.value) }
            Label { text:"S%" } SpinBox { id:sSpin; from:0; to:100; editable:true; onValueModified:editor.setHSV(hSpin.value,value,vSpin.value) }
            Label { text:"V%" } SpinBox { id:vSpin; from:0; to:100; editable:true; onValueModified:editor.setHSV(hSpin.value,sSpin.value,value) }
        }
        Rectangle {
            Layout.fillWidth:true; Layout.preferredHeight:76; radius:6
            color:editor.draft.panel || "#191e26"; border.color:editor.draft.line || "#394354"
            RowLayout { anchors.fill:parent; anchors.margins:8
                Rectangle { Layout.preferredWidth:75; Layout.fillHeight:true; color:editor.draft.raised || "#222936"; border.color:editor.draft.selection || "#8da7ff"; border.width:2; radius:5
                    Rectangle { anchors.right:parent.right; anchors.top:parent.top; anchors.margins:5; width:20; height:20; radius:10; color:editor.draft.check || "#8da7ff"; Label { anchors.centerIn:parent; text:"✓"; color:"#10141a" } }
                }
                ColumnLayout { Layout.fillWidth:true; Label { text:"Selected capsule"; color:editor.draft.text || "#e8edf5" } Label { text:"Preview and text contrast"; color:editor.draft.muted || "#9da8b8" } }
                Label { text:"Accent"; color:editor.draft.accent || "#8da7ff" }
            }
        }
        Label { Layout.fillWidth:true; wrapMode:Text.Wrap; color:"#ffbf70"; visible: !!editor.draft.text && (editor.contrast(editor.draft.text,editor.draft.panel)<4.5 || editor.contrast(editor.draft.selection,editor.draft.panel)<3 || editor.contrast(editor.draft.check,"#10141a")<4.5)
            text:"Low contrast: text or the selection border may be hard to distinguish." }
        Item { Layout.fillHeight:true }
    }
}
