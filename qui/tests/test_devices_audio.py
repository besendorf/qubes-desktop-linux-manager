"""Devices widget tests for switching between AudioVMs."""

# pylint: disable=protected-access,redefined-outer-name

import asyncio
from unittest import mock

import pytest

from qubesadmin import DEFAULT
from qubesadmin.exc import QubesException
from qubesadmin.tests.mock_app import MockDispatcher, MockQube, MockQubes
from qui.devices import actionable_widgets, backend, device_widget


@pytest.fixture
def qapp():
    """dom0, a running work qube and two AudioVMs, one of them halted"""
    app = MockQubes()
    for name, running, features in (
        ("work", True, {}),
        ("sys-audio", True, {"service.audiovm": "1"}),
        ("sys-bluetooth", False, {"service.audiovm": "1"}),
        ("sys-disabled", True, {"service.audiovm": ""}),
        ("call", True, {}),
        ("silent", True, {}),
    ):
        app._qubes[name] = MockQube(
            name=name, qapp=app, running=running, features=features
        )
    for mock_vm in app._qubes.values():
        for feature in (
            backend.FEATURE_HIDE_CHILDREN,
            backend.FEATURE_ATTACH_WITH_MIC,
            backend.FEATURE_AUDIOVM,
        ):
            mock_vm.features.setdefault(feature, None)
    for name, audiovm, is_default in (
        ("call", "sys-audio", False),
        ("silent", "", False),
    ):
        app._qubes[name].properties["audiovm"].value = audiovm
        app._qubes[name].properties["audiovm"].default = is_default
    app._global_properties["default_audiovm"].value = "dom0"
    app.update_vm_calls()
    app.update_global_properties()
    app.expected_calls[("dom0", "admin.deviceclass.List", None, None)] = (
        b"0\x00block\nmic\nusb\n"
    )
    return app


@pytest.fixture
def widget(qapp, monkeypatch):
    monkeypatch.setattr(device_widget.DevicesTray, "register", lambda self: True)
    tray = device_widget.DevicesTray(
        "org.qubes.qui.tray.Devices.test", qapp, MockDispatcher(qapp)
    )
    tray.widget_icon.set_visible(False)
    monkeypatch.setattr(tray, "emit_notification", mock.Mock())
    return tray


def audiovm_names(tray):
    return [vm.name for vm in tray.audio.sorted_audiovms]


def texts(widgets):
    """Labels of the given widgets, None for separators"""
    result = []
    for item in widgets:
        if isinstance(item, actionable_widgets.SeparatorItem):
            result.append(None)
        elif isinstance(
            item, (actionable_widgets.InfoHeader, actionable_widgets.EmptyInfo)
        ):
            result.append(item.get_text())
        elif isinstance(item, actionable_widgets.VMWithIcon):
            result.append(item.backend_label.get_text())
        else:
            result.append(item.text_label.get_text())
    return result


def shown_audio_items(tray):
    """Texts in the submenu for audio when the tray icon is clicked, None if it
    isn't in the menu"""
    menus = []
    with mock.patch.object(
        device_widget.Gtk.Menu,
        "popup_at_pointer",
        lambda menu, _event: menus.append(menu),
    ):
        tray.show_menu(None, None)
    for item in menus[0].get_children():
        if isinstance(item.get_child(), actionable_widgets.AudioWidget):
            submenu = item.get_submenu()
            return texts(child.get_child() for child in submenu.get_children())
    return None


def run(coroutine):
    asyncio.get_event_loop().run_until_complete(coroutine)


def test_find_audiovms(widget):
    assert audiovm_names(widget) == ["dom0", "sys-audio", "sys-bluetooth"]
    assert widget.audio.is_switchable


def test_audiovm_service_changes(widget, qapp):
    for name in ("sys-audio", "sys-bluetooth"):
        qapp._qubes[name].features["service.audiovm"] = ""
        qapp._qubes[name].update_calls()
        widget.update_audiovm(qapp.domains[name], "domain-feature-set:service.audiovm")
    assert audiovm_names(widget) == ["dom0"]
    assert not widget.audio.is_switchable

    qapp._qubes["work"].features["service.audiovm"] = "1"
    qapp._qubes["work"].update_calls()
    widget.update_audiovm(qapp.domains["work"], "domain-feature-set:service.audiovm")
    assert audiovm_names(widget) == ["dom0", "work"]


def test_audiovm_removed(widget):
    widget.remove_domain_item(None, "domain-pre-delete", vm="sys-audio")
    assert audiovm_names(widget) == ["dom0", "sys-bluetooth"]


def test_audiovms_reloaded(widget):
    widget.audio.audiovms.clear()
    widget.refresh_all(None, "connection-established")
    assert audiovm_names(widget) == ["dom0", "sys-audio", "sys-bluetooth"]


def test_menu_shown_only_with_a_choice(widget):
    assert "sys-audio" in shown_audio_items(widget)

    widget.remove_domain_item(None, "domain-pre-delete", vm="sys-audio")
    widget.remove_domain_item(None, "domain-pre-delete", vm="sys-bluetooth")
    assert shown_audio_items(widget) is None


def test_default_items(widget):
    audio_widget = actionable_widgets.AudioWidget(widget.audio)
    assert texts([audio_widget]) == ["Default: dom0"]
    items = list(audio_widget.get_child_widgets([], []))
    assert texts(items) == [
        "Default audio qube:",
        "dom0",
        "sys-audio",
        "sys-bluetooth (will be started)",
        None,
        "For a single qube:",
        "No running qubes",
    ]


def test_qube_items(widget):
    audio_widget = actionable_widgets.AudioWidget(widget.audio)
    items = list(audio_widget.get_child_widgets(sorted(widget.vms), []))
    # no AudioVMs, and no qubes with audio disabled
    qubes = items[texts(items).index("For a single qube:") + 1 :]
    assert texts(qubes) == ["call: sys-audio", "sys-disabled", "sys-net", "work"]

    def choices(item):
        return [
            (child.text_label.get_text(), child.is_current)
            for child in item.get_child_widgets()
        ]

    assert choices(qubes[0]) == [
        ("Default (dom0)", False),
        ("dom0", False),
        ("sys-audio", True),
        ("sys-bluetooth (will be started)", False),
    ]
    assert choices(qubes[-1]) == [
        ("Default (dom0)", True),
        ("dom0", False),
        ("sys-audio", False),
        ("sys-bluetooth (will be started)", False),
    ]


def test_no_default(widget, qapp):
    qapp._global_properties["default_audiovm"].value = ""
    qapp.update_global_properties()
    assert texts([actionable_widgets.AudioWidget(widget.audio)]) == ["Default: none"]


def fake_audio(running=True):
    """AudioRouting and an AudioVM that record what is called, in order"""
    calls = mock.Mock()
    calls.qapp = mock.Mock()
    audiovm = mock.MagicMock()
    audiovm.__str__.return_value = "sys-audio"
    audiovm.klass = "AppVM"
    audiovm.devices_denied = ""
    audiovm.is_running.return_value = running
    audiovm.start = calls.start
    audio = backend.AudioRouting(calls.qapp, calls.gtk_app)
    return audio, backend.VM(audiovm), calls


def titles(calls):
    return [call.args[0] for call in calls.gtk_app.emit_notification.call_args_list]


def test_set_default():
    audio, audiovm, calls = fake_audio()
    run(
        actionable_widgets.SetDefaultAudioVMWidget(
            audio, audiovm, False
        ).widget_action()
    )
    assert calls.qapp.default_audiovm is audiovm.vm_object
    calls.start.assert_not_called()
    assert titles(calls) == ["Audio switched"]


def test_set_default_starts_audiovm_first():
    audio, audiovm, calls = fake_audio(running=False)
    calls.qapp.default_audiovm = "old"
    calls.start.side_effect = lambda: seen.append(calls.qapp.default_audiovm)
    seen = []
    audio.set_default_audiovm(audiovm)
    assert seen == ["old"]
    assert calls.qapp.default_audiovm is audiovm.vm_object
    assert titles(calls) == ["Switching audio", "Audio switched"]


def test_failed_start_keeps_audiovm():
    audio, audiovm, calls = fake_audio(running=False)
    calls.qapp.default_audiovm = "old"
    calls.start.side_effect = QubesException("no memory")
    audio.set_default_audiovm(audiovm)
    assert calls.qapp.default_audiovm == "old"
    assert titles(calls) == ["Switching audio", "Error"]


def test_set_audiovm_of_qube():
    audio, audiovm, calls = fake_audio()
    qube = mock.Mock()
    qube.name = "work"
    item = actionable_widgets.SetAudioVMWidget(audio, qube, audiovm, False)
    run(item.widget_action())
    assert qube.vm_object.audiovm is audiovm.vm_object
    assert titles(calls) == ["Audio switched"]


def test_reset_audiovm_of_qube():
    audio, audiovm, calls = fake_audio(running=False)
    calls.qapp.default_audiovm = audiovm.vm_object
    qube = mock.Mock()
    qube.name = "work"
    item = actionable_widgets.SetAudioVMWidget(audio, qube, None, False)
    run(item.widget_action())
    # the default AudioVM is started as well
    calls.start.assert_called_once_with()
    assert qube.vm_object.audiovm is DEFAULT
    assert titles(calls) == ["Switching audio", "Audio switched"]
