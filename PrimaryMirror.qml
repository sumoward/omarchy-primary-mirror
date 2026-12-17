import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Io
import qs.Commons as Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "sumoward.primary-mirror"

  // Financial Times-inspired panel palette: salmon paper, ink text,
  // claret and teal accents, clean rules, Georgia display headings.
  // The bar widget itself stays with the Omarchy theme; theme status
  // colours are kept only for urgent semantics (see the badge border).
  readonly property color ftPaper: "#fff1e5"
  readonly property color ftCard: "#fff7ef"
  readonly property color ftInk: "#33302e"
  readonly property color ftMuted: "#66605c"
  readonly property color ftClaret: "#990f3d"
  readonly property color ftTeal: "#0d7680"
  readonly property color ftRule: "#ccc1b7"
  readonly property string ftSerif: "Georgia"

  readonly property string program: decodeURIComponent(Qt.resolvedUrl("omarchy-primary-mirror").toString().replace(/^file:\/\//, ""))
  readonly property string xdgState: Quickshell.env("XDG_STATE_HOME") || (Quickshell.env("HOME") + "/.local/state")
  readonly property string xdgConfig: Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config")
  readonly property string statePath: xdgState + "/omarchy/primary-mirror/state.json"
  readonly property string configPath: xdgConfig + "/omarchy/primary-mirror/config.json"

  property var state: null
  property bool refreshPending: false
  property bool error: false
  property bool popupOpen: false

  readonly property string mode: state ? state.mode : "stopped"
  readonly property bool isActive: mode === "active"
  readonly property bool isPaused: mode === "paused"
  readonly property bool isRunning: state !== null && state.running === true
  readonly property bool skipSensitive: state !== null ? state.skip_sensitive === true : true
  readonly property int mirroredCount: state !== null ? Number(state.mirrored_count || 0) : 0
  readonly property int maxBytes: state !== null ? Number(state.max_bytes || 65536) : 65536
  readonly property bool serviceInstalled: state !== null && state.service_installed === true
  readonly property string serviceCommand: state && state.service_command ? state.service_command : "omarchy-primary-mirror install-service"
  readonly property string maxBytesLabel: maxBytes >= 1024 ? Math.round(maxBytes / 1024) + " KiB" : maxBytes + " B"

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  function refresh() {
    if (statusProcess.running) {
      refreshPending = true
    } else {
      statusProcess.running = true
    }
  }

  function runAction(args) {
    if (actionProcess.running) return
    actionProcess.command = [root.program].concat(args)
    actionProcess.running = true
  }

  Component.onCompleted: refresh()

  FileView {
    path: root.state === null ? "" : root.statePath
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.refresh()
  }

  FileView {
    path: root.state === null ? "" : root.configPath
    watchChanges: true
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.refresh()
  }

  Timer {
    interval: 5000
    repeat: true
    running: true
    onTriggered: root.refresh()
  }

  Process {
    id: statusProcess
    command: [root.program, "status", "--json"]
    stdout: StdioCollector {
      onStreamFinished: {
        if (!text.trim()) return
        try {
          root.state = JSON.parse(text)
          root.error = false
        } catch (e) {
          root.error = true
        }
      }
    }
    onExited: function(exitCode) {
      if (exitCode !== 0) root.error = true
      if (root.refreshPending) {
        root.refreshPending = false
        Qt.callLater(root.refresh)
      }
    }
  }

  Process {
    id: actionProcess
    onExited: function(exitCode) {
      if (exitCode === 0) root.refresh()
      else root.error = true
    }
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: {
      if (root.error) return "!"
      if (!root.state) return "󰆏"
      return root.state.icon || (root.isActive ? "󰅌" : "󰆏")
    }
    dimmed: !root.isActive
    fixedHeight: vertical ? labelWidth + 16 : -1
    textRotation: vertical ? 90 : 0
    tooltipText: root.error
      ? "Primary Mirror could not run. Try omarchy-primary-mirror status in a terminal."
      : (root.state ? root.state.tooltip : "Primary Mirror is loading")
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) {
        root.runAction(["toggle"])
      } else if (mouseButton === Qt.MiddleButton) {
        root.runAction(["once", "--force"])
      } else {
        root.popupOpen = !root.popupOpen
        if (root.popupOpen) root.refresh()
      }
    }
  }

  PopupWindow {
    id: popup
    visible: root.popupOpen
    anchor.item: button
    anchor.edges: Edges.Bottom
    anchor.gravity: Edges.Bottom
    implicitWidth: 296
    implicitHeight: panelContent.implicitHeight + 28
    color: "transparent"

    Rectangle {
      anchors.fill: parent
      radius: Math.min(Commons.Style.cornerRadius || 2, 3)
      color: root.ftPaper
      border.width: 1
      border.color: root.ftRule

      ColumnLayout {
        id: panelContent
        anchors.fill: parent
        anchors.margins: 14
        spacing: 10

        Rectangle {
          Layout.fillWidth: true
          height: 3
          color: root.ftClaret
        }

        RowLayout {
          Layout.fillWidth: true
          spacing: 8

          Text {
            text: "Primary Mirror"
            color: root.ftInk
            font.family: root.ftSerif
            font.pixelSize: 16
            font.bold: true
            Layout.fillWidth: true
          }

          Rectangle {
            radius: 2
            color: root.error ? root.ftClaret : (root.isActive ? root.ftTeal : root.ftCard)
            border.width: 1
            border.color: root.error ? Commons.Color.urgent : root.ftRule
            implicitWidth: badgeText.implicitWidth + 14
            implicitHeight: 22

            Text {
              id: badgeText
              anchors.centerIn: parent
              text: root.state ? root.state.label : "Stopped"
              color: (root.error || root.isActive) ? root.ftPaper : root.ftMuted
              font.family: Commons.Style.fontFamily
              font.pixelSize: 11
              font.bold: true
            }
          }
        }

        Rectangle {
          Layout.fillWidth: true
          height: 1
          color: root.ftRule
        }

        RowLayout {
          Layout.fillWidth: true
          spacing: 8

          Text {
            text: "Mirroring"
            color: root.ftInk
            font.family: Commons.Style.fontFamily
            font.pixelSize: 12
            Layout.fillWidth: true
          }

          Rectangle {
            radius: 2
            color: toggleArea.containsMouse ? root.ftTeal : root.ftCard
            border.width: 1
            border.color: toggleArea.containsMouse ? root.ftTeal : root.ftRule
            implicitWidth: toggleLabel.implicitWidth + 18
            implicitHeight: 26

            Text {
              id: toggleLabel
              anchors.centerIn: parent
              text: !root.isRunning ? "Start" : (root.isPaused ? "Resume" : "Pause")
              color: toggleArea.containsMouse ? root.ftPaper : root.ftInk
              font.family: Commons.Style.fontFamily
              font.pixelSize: 11
              font.bold: true
            }

            MouseArea {
              id: toggleArea
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onClicked: root.runAction(["toggle"])
            }
          }

          Rectangle {
            visible: root.isRunning
            radius: 2
            color: stopArea.containsMouse ? root.ftClaret : root.ftCard
            border.width: 1
            border.color: root.ftClaret
            implicitWidth: stopLabel.implicitWidth + 14
            implicitHeight: 26

            Text {
              id: stopLabel
              anchors.centerIn: parent
              text: "Stop"
              color: stopArea.containsMouse ? root.ftPaper : root.ftClaret
              font.family: Commons.Style.fontFamily
              font.pixelSize: 11
            }

            MouseArea {
              id: stopArea
              anchors.fill: parent
              hoverEnabled: true
              cursorShape: Qt.PointingHandCursor
              onClicked: root.runAction(["stop"])
            }
          }
        }

        RowLayout {
          Layout.fillWidth: true
          spacing: 8

          Text {
            text: "Skip sensitive MIME"
            color: root.ftInk
            font.family: Commons.Style.fontFamily
            font.pixelSize: 12
            Layout.fillWidth: true
          }

          Rectangle {
            radius: 2
            color: root.skipSensitive ? root.ftTeal : root.ftCard
            border.width: 1
            border.color: root.skipSensitive ? root.ftTeal : root.ftRule
            implicitWidth: sensLabel.implicitWidth + 18
            implicitHeight: 26

            Text {
              id: sensLabel
              anchors.centerIn: parent
              text: root.skipSensitive ? "On" : "Off"
              color: root.skipSensitive ? root.ftPaper : root.ftMuted
              font.family: Commons.Style.fontFamily
              font.pixelSize: 11
              font.bold: true
            }

            MouseArea {
              anchors.fill: parent
              cursorShape: Qt.PointingHandCursor
              onClicked: root.runAction(["set-skip-sensitive", "toggle"])
            }
          }
        }

        RowLayout {
          Layout.fillWidth: true
          spacing: 8

          Text {
            text: "Mirrored copies"
            color: root.ftMuted
            font.family: Commons.Style.fontFamily
            font.pixelSize: 12
            Layout.fillWidth: true
          }

          Text {
            text: String(root.mirroredCount) + "  (max " + root.maxBytesLabel + ")"
            color: root.ftInk
            font.family: root.ftSerif
            font.pixelSize: 13
            font.bold: true
          }
        }

        Rectangle {
          Layout.fillWidth: true
          height: 1
          color: root.ftRule
        }

        ColumnLayout {
          Layout.fillWidth: true
          spacing: 6

          RowLayout {
            Layout.fillWidth: true

            Text {
              text: "Systemd user service"
              color: root.ftMuted
              font.family: Commons.Style.fontFamily
              font.pixelSize: 11
              Layout.fillWidth: true
            }

            Rectangle {
              radius: 2
              color: serviceArea.containsMouse ? root.ftTeal : root.ftCard
              border.width: 1
              border.color: serviceArea.containsMouse ? root.ftTeal : root.ftRule
              implicitWidth: serviceBtnText.implicitWidth + 14
              implicitHeight: 22

              Text {
                id: serviceBtnText
                anchors.centerIn: parent
                text: root.serviceInstalled ? "Reinstall" : "Install"
                color: serviceArea.containsMouse ? root.ftPaper : root.ftTeal
                font.family: Commons.Style.fontFamily
                font.pixelSize: 10
                font.bold: true
              }

              MouseArea {
                id: serviceArea
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.runAction(["install-service", "--enable"])
              }
            }
          }

          Rectangle {
            Layout.fillWidth: true
            radius: 2
            color: root.ftCard
            border.width: 1
            border.color: root.ftRule
            implicitHeight: cmdText.implicitHeight + 12

            Text {
              id: cmdText
              anchors.fill: parent
              anchors.margins: 6
              text: root.serviceCommand + " --enable"
              color: root.ftMuted
              font.family: Commons.Style.fontFamily || "monospace"
              font.pixelSize: 10
              elide: Text.ElideMiddle
            }
          }
        }
      }
    }
  }
}
