import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import KotonebotUi 1.0
import KotonebotUi.Components 1.0


// 基本设置：模拟器 + 启动/结束游戏
Item {
    id: root
    property var settingsCtrl
    property var errors: ({})

    property var emulatorInstances: []
    property bool enumerationLoading: false
    property bool emulatorNotInstalled: false
    property bool _hasEnumerated: false

    readonly property var emulatorTypeNames: ({
        mumu12v5: "MuMu 12 v5.x",
        leidian: "雷电",
        custom: "自定义",
        dmm: "DMM",
        playcover: "PlayCover (macOS)"
    })

    readonly property var validScreenshotMethods: ({
        mumu12v5:  [{ value: "auto", label: "自动" }, { value: "nemu_ipc", label: "nemu_ipc" } ],
        leidian:   [{ value: "auto", label: "自动" } ],
        custom:    [{ value: "auto", label: "自动" } ],
        dmm:       [{ value: "windows_native", label: "前台挂机" }, { value: "windows_background", label: "后台挂机" }, { value: "windows_background_cursor", label: "后台挂机（鼠标）" }],
        playcover: [{ value: "macos", label: "macos" }]
    })

    readonly property var lifecycle:  settingsCtrl?.config?.profile?.backend?.lifecycle  ?? {}
    readonly property var connection: settingsCtrl?.config?.profile?.backend?.connection ?? {}
    readonly property var backend:    settingsCtrl?.config?.profile?.backend              ?? {}
    readonly property var startGame:  settingsCtrl?.config?.profile?.tasks?.start_game   ?? {}
    readonly property var endGame:    settingsCtrl?.config?.profile?.tasks?.end_game      ?? {}
    readonly property var dmm:        settingsCtrl?.config?.profile?.dmm                  ?? {}

    // DMM 登录检查状态: "" = 未检查, "checking" = 检查中, 其余为结果 (ok / invalid / not_logged_in)
    property string dmmLoginStatus: ""
    property string dmmLoginMessage: ""

    readonly property string emuType: lifecycle.type ?? "custom"
    readonly property var validMethods: validScreenshotMethods[emuType] || [{ value: "auto", label: "自动" }]

    function _commit(path, key, value) {
        if (path.startsWith("shared.")) {
            settingsCtrl.sharedCtrl.setField(path.substring(7) + "." + key, value)
        } else {
            settingsCtrl.setField(path ? path + "." + key : key, value)
        }
    }

    function onEmulatorTypeSelected(type) {
        _commit("backend.lifecycle", "type", type)
        if (type === "mumu12v5") {
            _commit("backend.connection", "type", "auto")
        } else if (type !== "dmm" && type !== "playcover") {
            var ip = settingsCtrl?.config?.profile?.backend?.connection?.ip ?? "127.0.0.1"
            var port = settingsCtrl?.config?.profile?.backend?.connection?.port ?? 5555
            _commit("backend.connection", "type", "tcp")
            _commit("backend.connection", "ip", ip)
            _commit("backend.connection", "port", port)
        }
        var valid = validScreenshotMethods[type]
        if (valid && !valid.some(function(o) { return o.value === root.backend.screenshot_impl }))
            _commit("backend", "screenshot_impl", valid[0].value)
        root.emulatorNotInstalled = false
        root._hasEnumerated = false
        root.emulatorInstances = []
        root.enumerationLoading = true
        if (settingsCtrl) settingsCtrl.listEmulatorInstancesAsync(type)
    }

    Connections {
        target: settingsCtrl
        function onEmulatorInstancesReady(type, json) {
            if (type !== root.emuType) return
            root.emulatorInstances = JSON.parse(json)
            root.enumerationLoading = false
            root._hasEnumerated = true
        }
        function onEmulatorNotInstalled(type) {
            if (type !== root.emuType) return
            root.emulatorNotInstalled = true
            root.enumerationLoading = false
            root._hasEnumerated = true
        }
        function onDmmLoginCheckDone(status, message) {
            root.dmmLoginStatus = status
            root.dmmLoginMessage = message
        }
    }

    FormBinder {
        id: lifecycle_b
        data: root.lifecycle
        prefix: "backend.lifecycle"
        errors: root.errors
        onCommitted: function(key, value) { root._commit("backend.lifecycle", key, value) }
    }
    FormBinder {
        id: backend_b
        data: root.backend
        prefix: "backend"
        errors: root.errors
        onCommitted: function(key, value) { root._commit("backend", key, value) }
    }
    FormBinder {
        id: connection_b
        data: root.connection
        prefix: "backend.connection"
        errors: root.errors
        onCommitted: function(key, value) { root._commit("backend.connection", key, value) }
    }
    FormBinder {
        id: startGame_b
        data: root.startGame
        prefix: "tasks.start_game"
        errors: root.errors
        onCommitted: function(key, value) { root._commit("tasks.start_game", key, value) }
    }
    FormBinder {
        id: endGame_b
        data: root.endGame
        prefix: "tasks.end_game"
        errors: root.errors
        onCommitted: function(key, value) { root._commit("tasks.end_game", key, value) }
    }
    FormBinder {
        id: dmm_b
        data: root.dmm
        prefix: "dmm"
        errors: root.errors
        onCommitted: function(key, value) { root._commit("dmm", key, value) }
    }

    // 模拟器实例选项（MuMu / 雷电复用）— 未载入前返回 [] 以触发 FormInstancePicker.autoRefreshIfEmpty。
    // 枚举完成后只返回真实实例，避免把“请选择实例”作为一个可选值残留在列表中。
    readonly property var instanceOptions: {
        if (!root._hasEnumerated && root.emulatorInstances.length === 0 && !root.enumerationLoading)
            return []
        var opts = root.emulatorInstances.map(function(e) {
            return { label: "[" + e.id + "] " + e.name, value: e.id }
        })
        return opts
    }

    ScrollView {
        anchors.fill: parent
        contentWidth: availableWidth
        clip: true

    ColumnLayout {
        width: parent.width
        anchors.margins: 16
        spacing: 12

        // ── 设备 ────────────────────────────────────────
        GroupBox {
            title: "设备"
            Layout.fillWidth: true

            ColumnLayout {
                width: parent.width
                spacing: 8

                FormSegmentedButton {
                    label: "模拟器类型"
                    options: [
                        { label: "MuMu 12 v5.x",    value: "mumu12v5" },
                        { label: "雷电",              value: "leidian" },
                        { label: "自定义",            value: "custom" },
                        { label: "DMM",               value: "dmm" },
                        { label: "PlayCover (macOS)", value: "playcover" }
                    ]
                    value: root.emuType
                    onUserSelected: function(v) { root.onEmulatorTypeSelected(v) }
                }

                FormNotice {
                    Layout.fillWidth: true
                    visible: root.emulatorNotInstalled
                    style: "error"
                    content: "模拟器「" + (root.emulatorTypeNames[root.emuType] ?? root.emuType) + "」未安装。如果这是 bug，请向开发者反馈。"
                }

                // MuMu12v5 专属
                Loader {
                    active: root.emuType === "mumu12v5" && !root.emulatorNotInstalled
                    Layout.fillWidth: true
                    Layout.preferredHeight: item ? item.implicitHeight : 0
                    sourceComponent: Component {
                        ColumnLayout {
                            width: parent.width
                            spacing: 8
                            FormInstancePicker {
                                label: "选择多开实例"
                                options: root.instanceOptions
                                loading: root.enumerationLoading
                                binder: lifecycle_b
                                field: "instance_id"
                                onRefreshTriggered: {
                                    root.enumerationLoading = true
                                    settingsCtrl.listEmulatorInstancesAsync(root.emuType)
                                }
                            }
                            FormCheckBox {
                                binder: lifecycle_b
                                field: "check_and_start"
                                label: "自动启动模拟器"
                            }
                        }
                    }
                }

                // 雷电专属
                Loader {
                    active: root.emuType === "leidian" && !root.emulatorNotInstalled
                    Layout.fillWidth: true
                    Layout.preferredHeight: item ? item.implicitHeight : 0
                    sourceComponent: Component {
                        ColumnLayout {
                            width: parent.width
                            spacing: 8
                            FormInstancePicker {
                                label: "选择多开实例"
                                options: root.instanceOptions
                                loading: root.enumerationLoading
                                binder: lifecycle_b
                                field: "instance_id"
                                onRefreshTriggered: {
                                    root.enumerationLoading = true
                                    settingsCtrl.listEmulatorInstancesAsync(root.emuType)
                                }
                            }
                            FormTextField {
                                binder: lifecycle_b
                                field: "adb_emulator_name"
                                label: "ADB 模拟器名称（雷电专用）"
                            }
                            FormCheckBox {
                                binder: lifecycle_b
                                field: "check_and_start"
                                label: "自动启动模拟器"
                            }
                        }
                    }
                }

                // DMM / 自定义专属
                Loader {
                    active: root.emuType === "dmm" || root.emuType === "custom"
                    Layout.fillWidth: true
                    Layout.preferredHeight: item ? item.implicitHeight : 0
                    sourceComponent: Component {
                        ColumnLayout {
                            width: parent.width
                            spacing: 8
                            FormCheckBox {
                                binder: lifecycle_b
                                field: "check_and_start"
                                label: "自动启动"
                            }
                            FormTextField {
                                visible: root.lifecycle.check_and_start ?? false
                                label: "模拟器 exe 文件路径"
                                binder: lifecycle_b
                                field: "emulator_path"
                            }
                            FormTextField {
                                visible: root.lifecycle.check_and_start ?? false
                                label: "模拟器启动参数"
                                binder: lifecycle_b
                                field: "emulator_args"
                            }
                        }
                    }
                }
            }
        }

        // ── DMM ────────────────────────────────────────
        GroupBox {
            title: "DMM"
            Layout.fillWidth: true
            visible: root.emuType === "dmm" && !root.emulatorNotInstalled

            ColumnLayout {
                width: parent.width
                spacing: 8

                FormSegmentedButton {
                    label: "启动游戏方式"
                    options: [
                        { label: "通过官方DMM客户端", value: "official" },
                        { label: "通过小助手客户端",   value: "assistant" }
                    ]
                    binder: dmm_b
                    field: "launch_method"
                }

                FormCheckBox {
                    binder: dmm_b
                    field: "auto_update"
                    label: "启动时自动检查并更新游戏文件"
                    enabled: (root.dmm.launch_method ?? "official") === "assistant"
                    font.strikeout: !enabled
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8

                    Label {
                        text: "DMM 登录状态"
                    }
                    Button {
                        text: root.dmmLoginStatus === "checking" ? "检查中…" : "检查"
                        enabled: root.dmmLoginStatus !== "checking"
                        onClicked: {
                            root.dmmLoginStatus = "checking"
                            root.dmmLoginMessage = ""
                            if (settingsCtrl) settingsCtrl.checkDmmLoginAsync()
                        }
                    }
                    Label {
                        visible: root.dmmLoginMessage !== ""
                        text: root.dmmLoginMessage
                        color: root.dmmLoginStatus === "ok" ? "#2e7d32" : "#c62828"
                        wrapMode: Text.Wrap
                        Layout.fillWidth: true
                    }
                }
            }
        }

        // ── 连接 ────────────────────────────────────────
        GroupBox {
            title: "连接"
            Layout.fillWidth: true
            visible: root.emuType === "custom" && !root.emulatorNotInstalled

            ColumnLayout {
                width: parent.width
                spacing: 8

                FormTextField {
                    label: "ADB IP 地址"
                    help: "仅填 IP（如 127.0.0.1），不要包含端口；端口请在下方单独填写。"
                    binder: connection_b
                    field: "ip"
                }
                FieldRegistrar {
                    startParent: parent
                    binder: connection_b
                    field: "port"
                    label: "ADB 端口"
                }
                FormTextField {
                    label: "ADB 端口"
                    value: (root.connection.port ?? 5555).toString()
                    onUserEdited: function(v) { root._commit("backend.connection", "port", parseInt(v, 10) || 5555) }
                }
            }
        }

        // ── 控制 ────────────────────────────────────────
        GroupBox {
            title: "控制"
            Layout.fillWidth: true
            visible: !root.emulatorNotInstalled

            ColumnLayout {
                width: parent.width
                spacing: 8

                FormSegmentedButton {
                    label: "截图方法"
                    options: root.validMethods
                    binder: backend_b
                    field: "screenshot_impl"
                }

                FormNotice {
                    Layout.fillWidth: true
                    visible: root.emuType === "mumu12v5" && !["nemu_ipc", "auto"].includes(root.backend.screenshot_impl ?? "")
                    style: "tip"
                    title: "推荐配置"
                    content: "MuMu 模拟器推荐使用 nemu_ipc 截图方式，性能更佳且更稳定"
                }

                FormTextField {
                    label: "最小截图间隔（秒）"
                    value: {
                        var val = root.backend.target_screenshot_interval
                        return val != null ? Number(val).toFixed(1) : "0.5"
                    }
                    onUserEdited: function(v) {
                        var n = parseFloat(v)
                        if (!isNaN(n) && n >= 0)
                            root._commit("backend", "target_screenshot_interval", n)
                    }
                }

                Button {
                    visible: root.emuType === "dmm"
                    text: "重置游戏窗口位置"
                    onClicked: if (settingsCtrl) settingsCtrl.resetGameWindow()
                }
            }
        }

        // ── 启动游戏 ────────────────────────────────────
        GroupBox {
            title: "启动游戏"
            Layout.fillWidth: true

            ColumnLayout {
                width: parent.width
                spacing: 8

                FormCheckBox {
                    binder: startGame_b
                    field: "disable_gakumas_localify"
                    label: "自动禁用 Gakumas Localify 汉化"
                    enabled: root.emuType === "dmm"
                    font.strikeout: !enabled
                }
                FormCheckBox {
                    binder: startGame_b
                    field: "start_through_kuyo"
                    label: "通过Kuyo来启动游戏"
                    enabled: root.emuType === "mumu12v5" || root.emuType === "leidian" || root.emuType === "custom"
                    font.strikeout: !enabled
                }
            }
        }

        // ── 结束游戏 ────────────────────────────────────
        GroupBox {
            title: "结束游戏"
            Layout.fillWidth: true

            ColumnLayout {
                width: parent.width
                spacing: 8

                Label {
                    text: "注：执行单个任务不会触发下面这些，只有主页的启动按钮才会触发"
                    color: palette.placeholderText
                    font.pixelSize: 11
                    wrapMode: Text.Wrap
                    Layout.fillWidth: true
                }

                FormCheckBox {
                    binder: endGame_b
                    field: "exit_kaa"
                    label: "退出 kaa"
                }
                FormCheckBox {
                    binder: endGame_b
                    field: "kill_game"
                    label: "关闭游戏"
                }
                FormCheckBox {
                    binder: endGame_b
                    field: "kill_dmm"
                    label: "关闭 DMMGamePlayer"
                }
                FormCheckBox {
                    binder: endGame_b
                    field: "kill_emulator"
                    label: "关闭模拟器"
                }
                FormCheckBox {
                    binder: endGame_b
                    field: "shutdown"
                    label: "关闭系统"
                }
                FormCheckBox {
                    binder: endGame_b
                    field: "hibernate"
                    label: "休眠系统"
                }
                FormCheckBox {
                    binder: endGame_b
                    field: "restore_gakumas_localify"
                    label: "恢复 Gakumas Localify 汉化状态"
                    enabled: root.emuType === "dmm"
                    font.strikeout: !enabled
                }
            }
        }
    }
    } // ScrollView
}
