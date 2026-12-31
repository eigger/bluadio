from types import SimpleNamespace

from bluadio.devices import DeviceManager
from bluadio.hid import LONG_PRESS_S, HidManager
from bluadio.hid_evdev import EV_KEY


def test_learned_key_is_suppressed_until_release():
    inputs = []
    hid = HidManager(
        lambda: 0, lambda did, data: inputs.append(data), lambda *args: None
    )
    hid.on_connected("dev", "epoch")

    def send(value):
        hid.handle_raw(
            "dev",
            connection_epoch="epoch",
            event_type=EV_KEY,
            code=60,
            value=value,
            enabled=True,
            input_allowlist=["key_f2"],
            gesture_controls=[],
        )

    hid.start_learn("dev", requester_stream_id="stream", timeout_s=5)
    for value in (1, 2, 2, 1, 0):
        send(value)
    assert inputs == []
    send(1)
    send(0)
    assert [event["action"] for event in inputs] == ["press", "release"]


def test_node_loss_cancels_hid_state_and_recovers_same_epoch():
    now = [0.0]
    inputs, learned = [], []
    hid = HidManager(
        lambda: now[0],
        lambda did, data: inputs.append(data),
        lambda sid, did, data: learned.append(data),
    )
    hid.on_connected("dev", "epoch")
    manager = DeviceManager.__new__(DeviceManager)
    manager.hid = hid
    manager._records = {
        "dev": SimpleNamespace(device_id="dev", capabilities=["hid_input"])
    }
    manager._emit = lambda *args: None
    manager._public = lambda rec: {}

    def send(value):
        hid.handle_raw(
            "dev",
            connection_epoch="epoch",
            event_type=EV_KEY,
            code=59,
            value=value,
            enabled=True,
            input_allowlist=["key_f1"],
            gesture_controls=["key_f1"],
        )

    send(1)
    manager._on_hid_event(
        {"type": "hid_status", "device_id": "dev", "state": "unavailable"}
    )
    now[0] += LONG_PRESS_S + 1
    hid.tick()
    assert inputs == []
    hid.start_learn("dev", requester_stream_id="stream", timeout_s=5)
    manager._on_hid_event(
        {"type": "hid_status", "device_id": "dev", "state": "permission_denied"}
    )
    assert learned[-1]["status"] == "cancelled"
    assert not hid.has_active_learn("dev")
    send(1)
    now[0] += LONG_PRESS_S + 1
    hid.tick()
    assert inputs[-1]["action"] == "long_press"
