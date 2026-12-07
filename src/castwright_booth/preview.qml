// The program preview's picture and overlays (castwright/booth#3). preview.py pushes frames
// into the VideoOutput's sink and sets `live` and `note`.
import QtQuick
import QtMultimedia

Rectangle {
    id: root
    color: "black"
    property bool live: false
    property string note: ""

    VideoOutput {
        objectName: "video"
        anchors.fill: parent
        fillMode: VideoOutput.PreserveAspectFit
    }

    Rectangle {
        objectName: "badge"
        anchors { left: parent.left; top: parent.top; margins: 8 }
        radius: 3
        color: root.live ? "#d33a3a" : "#99000000"
        width: badgeText.implicitWidth + 12
        height: badgeText.implicitHeight + 4
        Text {
            id: badgeText
            anchors.centerIn: parent
            text: root.live ? "LIVE" : "PROGRAM"
            color: "white"
            font.bold: true
            font.pixelSize: 11
            font.letterSpacing: 1
        }
    }

    Text {
        objectName: "note"
        anchors.centerIn: parent
        width: parent.width - 32
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.WordWrap
        visible: root.note !== ""
        text: root.note
        color: "#c8c8c8"
    }
}
