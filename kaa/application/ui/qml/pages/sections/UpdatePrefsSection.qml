import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import KotonebotUi.Components 1.0

FormGroupBox {
    id: root
    title: "更新"

    property var prefsCtrl

    function _get(path) {
        var parts = path.split('.')
        var obj = root.prefsCtrl ? root.prefsCtrl.config : null
        for (var i = 0; i < parts.length; i++) {
            if (obj === undefined || obj === null) return undefined
            obj = obj[parts[i]]
        }
        return obj
    }

    function _set(path, value) {
        root.prefsCtrl.setField(path, value)
    }

    FormComboBox {
        label: "检查更新时机"
        value: root._get("misc.check_update") || "startup"
        options: [
            { label: "从不", value: "never" },
            { label: "启动时", value: "startup" }
        ]
        onUserSelected: function(v) { root._set("misc.check_update", v) }
    }

    FormCheckBox {
        label: "自动安装更新"
        value: root._get("misc.auto_install_update") === true
        onUserToggled: function(checked) { root._set("misc.auto_install_update", checked) }
    }

    FormComboBox {
        label: "更新通道"
        value: root._get("misc.update_channel") || "release"
        options: [
            { label: "稳定版", value: "release" },
            { label: "测试版", value: "beta" }
        ]
        onUserSelected: function(v) { root._set("misc.update_channel", v) }
    }
}
